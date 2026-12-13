from __future__ import annotations

import asyncio

import pytest
from langchain_core.runnables import RunnableLambda

from app.config.app_config import app_config
from app.llm.gateway import LLMGateway
from app.llm.model_router import ModelRoute
from app.llm.prompt_manager import PromptTemplateManager


class FakeRouter:
    def __init__(self, clients, *, fallback_model="fallback-model"):
        self.clients = clients
        self.primary_model = "primary-model"
        self.fallback_model = fallback_model
        self.created = []

    def route(self, *, fallback=False):
        return ModelRoute("fallback-model" if fallback else "primary-model", fallback_used=fallback)

    def create_client(self, model_name):
        self.created.append(model_name)
        client = self.clients[model_name]
        return client() if callable(client) and not hasattr(client, "invoke") else client


def prompt_manager(tmp_path):
    (tmp_path / "echo.prompt").write_text("hello {name}", encoding="utf-8")
    return PromptTemplateManager(prompt_dir=tmp_path, version="test")


@pytest.mark.asyncio
async def test_gateway_invokes_primary_model(tmp_path, monkeypatch):
    monkeypatch.setattr(app_config.llm, "max_retries", 0)
    router = FakeRouter({"primary-model": RunnableLambda(lambda payload: "ok")})
    gateway = LLMGateway(router=router, prompt_manager=prompt_manager(tmp_path))

    result = await gateway.ainvoke_text("echo", {"name": "world"})

    assert result == "ok"
    assert router.created == ["primary-model"]
    assert gateway.last_model_name == "primary-model"
    assert gateway.last_fallback_used is False


@pytest.mark.asyncio
async def test_gateway_retries_retryable_error(tmp_path, monkeypatch):
    monkeypatch.setattr(app_config.llm, "max_retries", 2)
    attempts = {"count": 0}

    async def flaky(payload):
        attempts["count"] += 1
        if attempts["count"] < 2:
            raise TimeoutError("timeout")
        return "ok"

    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    router = FakeRouter({"primary-model": RunnableLambda(flaky)})
    gateway = LLMGateway(router=router, prompt_manager=prompt_manager(tmp_path), sleep=fake_sleep)

    result = await gateway.ainvoke_text("echo", {"name": "world"})

    assert result == "ok"
    assert attempts["count"] == 2
    assert sleeps == [1.0]


@pytest.mark.asyncio
async def test_gateway_falls_back_after_primary_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(app_config.llm, "max_retries", 0)
    router = FakeRouter(
        {
            "primary-model": RunnableLambda(lambda payload: (_ for _ in ()).throw(TimeoutError("timeout"))),
            "fallback-model": RunnableLambda(lambda payload: "fallback-ok"),
        }
    )
    gateway = LLMGateway(router=router, prompt_manager=prompt_manager(tmp_path))

    result = await gateway.ainvoke_text("echo", {"name": "world"})

    assert result == "fallback-ok"
    assert router.created == ["primary-model", "fallback-model"]
    assert gateway.last_model_name == "fallback-model"
    assert gateway.last_fallback_used is True


@pytest.mark.asyncio
async def test_gateway_applies_hard_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(app_config.llm, "max_retries", 0)
    monkeypatch.setattr(app_config.llm, "timeout_seconds", 0.001)

    async def slow(_payload):
        await asyncio.sleep(0.05)
        return "late"

    router = FakeRouter({"primary-model": RunnableLambda(slow)}, fallback_model="")
    gateway = LLMGateway(router=router, prompt_manager=prompt_manager(tmp_path))

    with pytest.raises(TimeoutError):
        await gateway.ainvoke_text("echo", {"name": "world"})
    assert router.created == ["primary-model"]


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True])
async def test_stream_fallback_only_before_first_visible_chunk(tmp_path, partial):
    async def interrupted(prompt):
        assert prompt.to_string() == "hello ok"
        yield ""
        if partial:
            yield "first"
        raise TimeoutError

    router = FakeRouter(
        {
            "primary-model": RunnableLambda(interrupted),
            "fallback-model": RunnableLambda(lambda _: "second"),
        }
    )
    gateway = LLMGateway(router=router, prompt_manager=prompt_manager(tmp_path))
    stream = gateway.astream_text("echo", {"name": "ok"})
    if partial:
        assert await anext(stream) == "first"
        with pytest.raises(TimeoutError):
            await anext(stream)
        assert router.created == ["primary-model"]
    else:
        assert [chunk async for chunk in stream] == ["second"]
        assert router.created == ["primary-model", "fallback-model"]
        assert gateway.last_model_name == "fallback-model"
        assert gateway.last_fallback_used


@pytest.mark.asyncio
async def test_gateway_streaming_records_output(tmp_path, monkeypatch):
    monkeypatch.setattr(app_config.llm, "max_retries", 0)
    router = FakeRouter({"primary-model": RunnableLambda(lambda payload: "stream-ok")})
    gateway = LLMGateway(router=router, prompt_manager=prompt_manager(tmp_path))

    chunks = [chunk async for chunk in gateway.astream_text("echo", {"name": "world"})]

    assert "".join(chunks) == "stream-ok"
    assert gateway.last_output_tokens > 0


@pytest.mark.asyncio
async def test_gateway_structured_output_uses_schema(tmp_path, monkeypatch):
    from pydantic import BaseModel

    class Result(BaseModel):
        value: str

    class Structured:
        async def ainvoke(self, payload):
            assert payload.to_string() == "hello ok"
            return {"value": "ok"}

    class Client:
        def with_structured_output(self, schema):
            assert schema is Result
            return Structured()

    monkeypatch.setattr(app_config.llm, "max_retries", 0)
    router = FakeRouter({"primary-model": Client()})
    gateway = LLMGateway(router=router, prompt_manager=prompt_manager(tmp_path))

    result = await gateway.ainvoke_structured("echo", {"name": "ok"}, Result)

    assert result == Result(value="ok")


@pytest.mark.asyncio
async def test_gateway_structured_output_falls_back_when_provider_rejects_native_mode(tmp_path, monkeypatch):
    from pydantic import BaseModel

    class Result(BaseModel):
        value: str

    class Client(RunnableLambda):
        def __init__(self):
            super().__init__(lambda payload: '{"value": "fallback-ok"}')

        def with_structured_output(self, schema):
            raise ValueError("structured output is not supported")

    monkeypatch.setattr(app_config.llm, "max_retries", 0)
    router = FakeRouter({"primary-model": Client()})
    gateway = LLMGateway(router=router, prompt_manager=prompt_manager(tmp_path))

    result = await gateway.ainvoke_structured("echo", {"name": "ignored"}, Result)

    assert result == Result(value="fallback-ok")
