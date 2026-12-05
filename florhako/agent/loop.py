"""Цикл агента: YandexGPT → вызовы инструментов → YandexGPT → … → ответ текстом."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from florhako.agent.prompts import system_prompt
from florhako.agent.session import PaymentOut, PhotoOut
from florhako.agent.tools import ToolContext, Toolbox

log = logging.getLogger(__name__)

MAX_STEPS = 8
# YandexGPT иногда пишет вызов инструмента текстом: «[compose_bouquet]\n{"budget": 20000}»
_TEXT_CALL = re.compile(r"\[([a-z_]+)\]\s*(?=\{)")
FALLBACK = "Извините, я запутался. Опишите, пожалуйста, какой букет нужен — повод и бюджет."


@dataclass
class AgentReply:
    text: str
    outbox: list[PhotoOut | PaymentOut] = field(default_factory=list)


class FlowerAgent:
    def __init__(self, llm: Any, model: str, toolbox: Toolbox, shop_name: str, temperature: float = 0.3):
        """llm — openai.AsyncOpenAI (YandexGPT через OpenAI-совместимый API) или подделка в тестах."""
        self.llm = llm
        self.model = model
        self.toolbox = toolbox
        self.shop_name = shop_name
        self.temperature = temperature

    async def handle(self, ctx: ToolContext, text: str) -> AgentReply:
        """Если нейросеть недоступна — откатываем историю, чтобы диалог не сломался."""
        mark = len(ctx.session.history)
        try:
            return await self._run(ctx, text)
        except Exception:
            del ctx.session.history[mark:]
            raise

    async def _run(self, ctx: ToolContext, text: str) -> AgentReply:
        session = ctx.session
        session.history.append({"role": "user", "content": text})
        tools = self.toolbox.specs(session.role)
        for _ in range(MAX_STEPS):
            messages = [{"role": "system", "content": system_prompt(session.role, self.shop_name)},
                        *session.history]
            response = await self.llm.chat.completions.create(
                model=self.model, messages=messages, tools=tools, tool_choice="auto",
                temperature=self.temperature)
            msg = response.choices[0].message
            calls = msg.tool_calls or self._calls_from_text(msg.content or "", tools)
            if not calls:
                answer = (msg.content or "").strip() or "Готово!"
                session.history.append({"role": "assistant", "content": answer})
                session.trim()
                return AgentReply(answer, ctx.outbox)

            session.history.append({
                "role": "assistant", "content": (msg.content or "") if msg.tool_calls else "",
                "tool_calls": [{"id": c.id, "type": "function",
                                "function": {"name": c.function.name, "arguments": c.function.arguments}}
                               for c in calls],
            })
            # инструменты одного шага независимы — выполняем параллельно (картинки особенно долгие)
            results = await asyncio.gather(*(self._call(c, ctx) for c in calls))
            session.history.extend(results)
        session.trim()
        return AgentReply(FALLBACK, ctx.outbox)

    @staticmethod
    def _calls_from_text(content: str, tools: list[dict[str, Any]]) -> list[Any]:
        """Распознать вызовы инструментов, которые модель написала текстом вместо tool_calls."""
        known = {t["function"]["name"] for t in tools}
        decoder = json.JSONDecoder()
        calls = []
        for match in _TEXT_CALL.finditer(content):
            if match.group(1) not in known:
                continue
            try:
                args, _ = decoder.raw_decode(content, match.end())
            except json.JSONDecodeError:
                continue
            calls.append(SimpleNamespace(id=f"text-call-{len(calls) + 1}", function=SimpleNamespace(
                name=match.group(1), arguments=json.dumps(args, ensure_ascii=False))))
        if calls:
            log.info("Вызовы инструментов распознаны из текста: %s", [c.function.name for c in calls])
        return calls

    async def _call(self, call: Any, ctx: ToolContext) -> dict[str, Any]:
        try:
            args = json.loads(call.function.arguments or "{}")
        except json.JSONDecodeError:
            args = {}
        if not isinstance(args, dict):
            args = {}
        log.info("Инструмент %s %s", call.function.name, args)
        result = await self.toolbox.execute(call.function.name, args, ctx)
        return {"role": "tool", "tool_call_id": call.id,
                "content": json.dumps(result, ensure_ascii=False, default=str)}
