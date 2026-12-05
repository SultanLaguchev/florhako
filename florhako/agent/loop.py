"""Цикл агента: YandexGPT → вызовы инструментов → YandexGPT → … → ответ текстом."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from florhako.agent.prompts import system_prompt
from florhako.agent.session import PaymentOut, PhotoOut
from florhako.agent.tools import ToolContext, Toolbox

log = logging.getLogger(__name__)

MAX_STEPS = 8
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
                model=self.model, messages=messages, tools=tools, temperature=self.temperature)
            msg = response.choices[0].message
            calls = msg.tool_calls or []
            if not calls:
                answer = (msg.content or "").strip() or "Готово!"
                session.history.append({"role": "assistant", "content": answer})
                session.trim()
                return AgentReply(answer, ctx.outbox)

            session.history.append({
                "role": "assistant", "content": msg.content or "",
                "tool_calls": [{"id": c.id, "type": "function",
                                "function": {"name": c.function.name, "arguments": c.function.arguments}}
                               for c in calls],
            })
            # инструменты одного шага независимы — выполняем параллельно (картинки особенно долгие)
            results = await asyncio.gather(*(self._call(c, ctx) for c in calls))
            session.history.extend(results)
        session.trim()
        return AgentReply(FALLBACK, ctx.outbox)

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
