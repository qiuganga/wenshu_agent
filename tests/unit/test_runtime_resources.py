from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.clients.embedding_client_manager import EmbeddingClientManager
from app.clients.mysql_client_manager import MysqlClientManager
from app.config.app_config import DBConfig, EmbeddingConfig
from app.core import telemetry
from app.core.shutdown import ShutdownManager


def test_mysql_special_characters_do_not_change_endpoint():
    config = DBConfig(user="a@b", password=":/@?#%", database="demo")
    url = MysqlClientManager(config)._get_url()
    assert (url.username, url.password, url.host) == (config.user, config.password, config.host)
    assert config.password not in str(url)


@pytest.mark.asyncio
async def test_embedding_reuses_one_pool_and_closes_once(monkeypatch):
    events = []
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[[0.5]])))

    def create(**options):
        events.append(options)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", create)
    manager = EmbeddingClientManager(EmbeddingConfig())
    manager.init()
    assert await manager.client.aembed_query("one") == [0.5]
    manager.init()
    assert await manager.client.aembed_documents(["two"]) == [[0.5]]
    assert len(events) == 1
    await manager.close()
    await manager.close()
    assert client.is_closed and manager.client is None


@pytest.mark.asyncio
async def test_failed_startup_closes_initialized_clients(monkeypatch):
    runtime = import_module("app.core.lifespan")
    monkeypatch.setenv("APP_SKIP_RUNTIME_CONFIG_VALIDATION", "1")
    managers = {}
    for name in ("redis", "embedding", "qdrant", "es", "meta_mysql", "dw_mysql"):
        manager = SimpleNamespace(init=MagicMock(), close=AsyncMock())
        monkeypatch.setattr(runtime, name + "_client_manager", manager)
        managers[name] = manager
    managers["es"].init.side_effect = RuntimeError("startup failed")
    monkeypatch.setattr(runtime, "telemetry_manager", MagicMock(shutdown=AsyncMock()))
    monkeypatch.setattr(runtime, "admission_controller", AsyncMock())
    monkeypatch.setattr(runtime, "request_dedup_registry", AsyncMock())
    with pytest.raises(RuntimeError, match="startup failed"):
        async with runtime.lifespan(None):
            pytest.fail("startup must fail before serving requests")
    for name in ("redis", "embedding", "qdrant"):
        managers[name].init.assert_called_once()
        managers[name].close.assert_awaited_once()
    managers["meta_mysql"].init.assert_not_called()
    runtime.telemetry_manager.shutdown.assert_awaited_once()


@pytest.mark.asyncio
async def test_cleanup_failure_does_not_skip_other_resources():
    close = AsyncMock()
    with pytest.raises(ExceptionGroup) as error:
        await ShutdownManager(timeout_seconds=1).run(
            stop_accepting=AsyncMock(), cleanup_steps=[AsyncMock(side_effect=ConnectionError), close]
        )
    close.assert_awaited_once()
    assert isinstance(error.value.exceptions[0], ConnectionError)


def test_trace_records_error_status_without_exception_details(monkeypatch):
    manager = telemetry.TelemetryManager()
    manager.enabled = True
    manager._tracer = MagicMock()
    monkeypatch.setattr(telemetry, "trace", SimpleNamespace(StatusCode=SimpleNamespace(ERROR="ERROR")))
    with pytest.raises(RuntimeError):
        with manager.span("llm.request"):
            raise RuntimeError("private provider response")
    start = manager._tracer.start_as_current_span
    assert start.call_args.kwargs["record_exception"] is False
    assert start.call_args.kwargs["set_status_on_exception"] is False
    start.return_value.__enter__.return_value.set_status.assert_called_once_with("ERROR")
