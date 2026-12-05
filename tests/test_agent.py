import json
from types import SimpleNamespace

import pytest

from florhako.agent import CUSTOMER, FlowerAgent, PhotoOut, Session, ToolContext


def call(id, name, args):
    return SimpleNamespace(id=id, function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def reply(content="", calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=calls))])


class ScriptedLLM:
    """Подделка YandexGPT: отдаёт заранее заданные ответы и запоминает запросы."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        self.requests.append(kw)
        if not self.replies:
            raise RuntimeError("LLM down")
        return self.replies.pop(0)


async def test_tool_call_then_answer(toolbox):
    llm = ScriptedLLM(reply(calls=[call("c1", "compose_bouquet", {"budget": 20000})]),
                      reply("Вот три варианта: от 15 до 19,6 тысячи."))
    agent = FlowerAgent(llm, "gpt://folder/yandexgpt/latest", toolbox, "FlorHako")
    ctx = ToolContext(Session(1, CUSTOMER))
    result = await agent.handle(ctx, "Букет на 20 тысяч")
    assert result.text.startswith("Вот три варианта")
    assert len([x for x in result.outbox if isinstance(x, PhotoOut)]) == 3
    tool_msg = json.loads(ctx.session.history[2]["content"])
    assert max(o["total"] for o in tool_msg["options"]) >= 19000
    first = llm.requests[0]
    assert first["messages"][0]["role"] == "system" and "FlorHako" in first["messages"][0]["content"]
    assert {t["function"]["name"] for t in first["tools"]} >= {"compose_bouquet", "create_payment"}
    assert len(llm.requests[1]["messages"]) == 4  # system, user, assistant(tool_calls), tool


async def test_llm_failure_rolls_back_history(toolbox):
    agent = FlowerAgent(ScriptedLLM(), "m", toolbox, "FlorHako")
    ctx = ToolContext(Session(1, CUSTOMER))
    with pytest.raises(RuntimeError):
        await agent.handle(ctx, "привет")
    assert ctx.session.history == []


async def test_endless_tool_calls_are_stopped(toolbox):
    llm = ScriptedLLM(*[reply(calls=[call(f"c{i}", "get_stock", {})]) for i in range(20)])
    result = await FlowerAgent(llm, "m", toolbox, "FlorHako").handle(ToolContext(Session(1, CUSTOMER)), "?")
    assert "запутался" in result.text and len(llm.requests) == 8


async def test_broken_json_arguments(toolbox):
    bad = SimpleNamespace(id="x", function=SimpleNamespace(name="get_stock", arguments="{oops"))
    llm = ScriptedLLM(reply(calls=[bad]), reply("ok"))
    assert (await FlowerAgent(llm, "m", toolbox, "F").handle(ToolContext(Session(1, CUSTOMER)), "?")).text == "ok"


def test_history_trim_starts_with_user():
    s = Session(1)
    for i in range(20):
        s.history += [{"role": "user", "content": str(i)},
                      {"role": "assistant", "content": "", "tool_calls": []},
                      {"role": "tool", "content": "{}"}]
    s.trim()
    assert len(s.history) <= 30 and s.history[0]["role"] == "user"


async def test_tool_call_written_as_text_is_executed(toolbox):
    # так иногда отвечает YandexGPT вместо tool_calls
    text = 'Сейчас подберу.\n\n[compose_bouquet]\n{"budget": 5000, "colors": ["нежные"]}'
    llm = ScriptedLLM(reply(text), reply("Готово, три варианта выше."))
    ctx = ToolContext(Session(1, CUSTOMER))
    result = await FlowerAgent(llm, "m", toolbox, "F").handle(ctx, "букет на 5000")
    assert len(result.outbox) == 3 and result.text.startswith("Готово")
    assert ctx.session.history[1]["tool_calls"][0]["function"]["name"] == "compose_bouquet"


async def test_unknown_text_call_is_plain_answer(toolbox):
    llm = ScriptedLLM(reply('[restock]\n{"item_id": "peony", "qty": 5}'))  # нет у клиента
    result = await FlowerAgent(llm, "m", toolbox, "F").handle(ToolContext(Session(1, CUSTOMER)), "?")
    assert result.text.startswith("[restock]") and result.outbox == []
