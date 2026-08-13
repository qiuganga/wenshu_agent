from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Any, TypeVar

from app.agent.nodes._budget import effective_timeout
from app.config.app_config import app_config
from app.core.logging import logger

T = TypeVar("T")


async def recall_with_timeout(
    operation: Awaitable[T],
    *,
    state: Any,
    node: str,
    operation_name: str,
    default: T,
) -> T:
    timeout_seconds = effective_timeout(state, app_config.agent.recall_timeout_seconds)
    try:
        return await asyncio.wait_for(operation, timeout=timeout_seconds)
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        logger.warning(f"{node} {operation_name} timed out timeout_seconds={timeout_seconds}")
        return default
    except Exception as exc:
        logger.warning(f"{node} {operation_name} failed exception_type={type(exc).__name__}")
        return default
