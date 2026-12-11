from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from functools import partial
from itertools import batched
from typing import Any, TypeVar

from app.agent.nodes._budget import effective_timeout
from app.agent.ranking.models import ScoredCandidate
from app.agent.state import DataAgentState
from app.config.app_config import app_config
from app.core.logging import logger
from app.repository.qdrant.base_qdrant_repository import BaseQdrantRepository

T = TypeVar("T")
_EMBEDDING_BATCH_SIZE = 16


async def recall_with_timeout(
    operation: Callable[[], Awaitable[T]],
    *,
    state: Any,
    node: str,
    operation_name: str,
    default: T,
) -> T:
    timeout_seconds = effective_timeout(state, app_config.agent.recall_timeout_seconds)
    try:
        return await asyncio.wait_for(operation(), timeout=timeout_seconds)
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        logger.warning(f"{node} {operation_name} timed out timeout_seconds={timeout_seconds}")
        return default
    except Exception as exc:
        logger.warning(f"{node} {operation_name} failed exception_type={type(exc).__name__}")
        return default


async def recall_embedding_batches(
    keywords: list[str],
    *,
    embed_batch: Callable[[list[str]], Awaitable[list[list[float]]]],
    embed_one: Callable[[str], Awaitable[list[float]]],
    state: DataAgentState,
    node: str,
) -> AsyncIterator[list[list[float]]]:
    for batch in batched(dict.fromkeys(keywords), _EMBEDDING_BATCH_SIZE, strict=False):
        if len(batch) > 1:
            embeddings: list[list[float]] = await recall_with_timeout(
                partial(embed_batch, list(batch)),
                state=state,
                node=node,
                operation_name="embedding_batch",
                default=[],
            )
            if (
                isinstance(embeddings, list)
                and len(embeddings) == len(batch)
                and all(isinstance(vector, list) for vector in embeddings)
            ):
                yield [vector for vector in embeddings if vector]
                continue

        vectors = []
        for keyword in batch:
            vector: list[float] = await recall_with_timeout(
                partial(embed_one, keyword), state=state, node=node, operation_name="embedding", default=[]
            )
            if vector:
                vectors.append(vector)
        yield vectors


async def search_recall_candidates[PayloadT](
    repository: BaseQdrantRepository[PayloadT],
    embeddings: list[list[float]],
    *,
    state: DataAgentState,
    node: str,
) -> AsyncIterator[ScoredCandidate[PayloadT]]:
    if len(embeddings) > 1 and hasattr(repository, "search_batch_with_scores"):
        batches = await recall_with_timeout(
            partial(repository.search_batch_with_scores, embeddings),
            state=state,
            node=node,
            operation_name="qdrant_search_batch",
            default=None,
        )
        if batches is not None:
            for candidates in batches:
                for candidate in candidates:
                    yield candidate
            return

    for embedding in embeddings:
        if hasattr(repository, "search_with_scores"):
            candidates = await recall_with_timeout(
                partial(repository.search_with_scores, embedding),
                state=state,
                node=node,
                operation_name="qdrant_search",
                default=[],
            )
        else:
            payloads: list[PayloadT] = await recall_with_timeout(
                partial(repository.search, embedding),
                state=state,
                node=node,
                operation_name="qdrant_search",
                default=[],
            )
            candidates = [ScoredCandidate(payload, 0.0) for payload in payloads]
        for candidate in candidates:
            yield candidate
