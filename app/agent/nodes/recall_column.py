from functools import partial

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.nodes._recall_utils import recall_embedding_batches, recall_with_timeout, search_recall_rankings
from app.agent.ranking.fusion import RecallFusion
from app.agent.state import DataAgentState
from app.core.logging import logger
from app.llm.gateway import llm_gateway as llm
from app.models.qdrant.column_info_qdrant import ColumnInfoQdrant


async def recall_column(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    writer = runtime.stream_writer
    writer({"event": "stage", "node": "recall_column", "message": "Recalling columns"})

    query = state["query"]
    keywords = state.get("keywords", [])
    embedding_client = runtime.context["embedding_client"]
    repository = runtime.context["column_qdrant_repository"]

    expanded_keywords: object = await recall_with_timeout(
        partial(llm.ainvoke_json, "extend_keywords_for_column_recall", {"query": query}),
        state=state,
        node="recall_column",
        operation_name="keyword_expansion",
        default=[],
    )
    if not isinstance(expanded_keywords, list):
        expanded_keywords = []

    retrieved_map: dict[str, ColumnInfoQdrant] = {}
    fusion = RecallFusion()
    async for embeddings in recall_embedding_batches(
        keywords + [str(value) for value in expanded_keywords],
        embed_batch=embedding_client.aembed_documents,
        embed_one=embedding_client.aembed_query,
        state=state,
        node="recall_column",
    ):
        async for ranking in search_recall_rankings(repository, embeddings, state=state, node="recall_column"):
            fusion.add((hit.payload["table_id"], hit.score) for hit in ranking)
            for candidate in ranking:
                payload = candidate.payload
                retrieved_map.setdefault(payload["id"], payload)

    retrieved = list(retrieved_map.values())
    logger.info(f"recall column count={len(retrieved)}")
    return {
        "retrieved_columns": retrieved,
        "table_candidates": retrieved,
        "table_vector_scores": fusion.peaks,
        "table_rrf_scores": fusion.consensus(),
    }
