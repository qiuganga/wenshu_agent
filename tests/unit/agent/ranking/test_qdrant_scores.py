from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from app.repository.qdrant.base_qdrant_repository import BaseQdrantRepository


class FakeClient:
    def __init__(self):
        self.last_query_kwargs = {}

    async def collection_exists(self, collection_name):
        return True

    async def query_points(self, **kwargs):
        self.last_query_kwargs = kwargs
        return SimpleNamespace(
            points=[
                SimpleNamespace(payload={"id": "a"}, score=0.7),
                SimpleNamespace(payload={"id": "b"}, score=float("nan")),
                SimpleNamespace(payload={"id": "c"}),
            ]
        )


class FakeRepository(BaseQdrantRepository[dict]):
    collection_name = "test"


async def test_search_with_scores_preserves_search_compatibility_and_sanitizes_scores() -> None:
    client = FakeClient()
    repository = FakeRepository(client)

    scored = await repository.search_with_scores([0.1, 0.2])
    payloads = await repository.search([0.1, 0.2])

    assert [candidate.score for candidate in scored] == [0.7, 0.0, 0.0]
    assert payloads == [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    assert client.last_query_kwargs["score_threshold"] == 0.45


async def test_search_with_scores_allows_explicit_threshold_override() -> None:
    client = FakeClient()
    repository = FakeRepository(client)

    await repository.search_with_scores([0.1, 0.2], score_threshold=0.8)

    assert client.last_query_kwargs["score_threshold"] == 0.8


async def test_batch_search_matches_single_search_with_payloads_and_threshold():
    client = AsyncQdrantClient(":memory:")
    repository = FakeRepository(client)
    await client.create_collection(
        repository.collection_name, vectors_config=VectorParams(size=2, distance=Distance.COSINE)
    )
    try:
        await client.upsert(
            repository.collection_name,
            points=[
                PointStruct(id=1, vector=[1.0, 0.0], payload={"id": "a"}),
                PointStruct(id=2, vector=[0.0, 1.0], payload={"id": "b"}),
            ],
        )
        queries = [[0.0, 1.0], [-1.0, -1.0], [1.0, 0.0]]
        scored = await repository.search_batch_with_scores(queries, score_threshold=0.8, limit=1)
        singles = [await repository.search_with_scores(query, score_threshold=0.8, limit=1) for query in queries]
        assert scored == singles
        assert [[item.payload for item in batch] for batch in scored] == [[{"id": "b"}], [], [{"id": "a"}]]
    finally:
        await client.close()


async def test_batch_checks_collection_once_and_rejects_incomplete_response():
    client = SimpleNamespace(
        collection_exists=AsyncMock(return_value=True), query_batch_points=AsyncMock(return_value=[])
    )
    repository = FakeRepository(client)
    with pytest.raises(ValueError, match="response count"):
        await repository.search_batch_with_scores([[1.0], [2.0]])
    client.collection_exists.assert_awaited_once_with(repository.collection_name)
    request = client.query_batch_points.await_args.kwargs["requests"][0]
    assert (request.query, request.score_threshold, request.limit, request.with_payload) == ([1.0], 0.45, 5, True)
