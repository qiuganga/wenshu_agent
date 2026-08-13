from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.nodes._recall_utils import recall_with_timeout
from app.agent.ranking.models import ScoredCandidate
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

    expanded_keywords = await recall_with_timeout(
        llm.ainvoke_json("extend_keywords_for_column_recall", {"query": query}),
        state=state,
        node="recall_column",
        operation_name="keyword_expansion",
        default=[],
    )
    if not isinstance(expanded_keywords, list):
        expanded_keywords = []

    retrieved_map: dict[str, ColumnInfoQdrant] = {}
    table_vector_scores: dict[str, float] = {}
    for keyword in list(dict.fromkeys(keywords + [str(value) for value in expanded_keywords])):
        embedding = await recall_with_timeout(
            embedding_client.aembed_query(keyword),
            state=state,
            node="recall_column",
            operation_name="embedding",
            default=[],
        )
        if not embedding:
            continue
        if hasattr(repository, "search_with_scores"):
            scored_payloads: list[ScoredCandidate[ColumnInfoQdrant]] = await recall_with_timeout(
                repository.search_with_scores(embedding),
                state=state,
                node="recall_column",
                operation_name="qdrant_search",
                default=[],
            )
        else:
            payloads: list[ColumnInfoQdrant] = await recall_with_timeout(
                repository.search(embedding),
                state=state,
                node="recall_column",
                operation_name="qdrant_search",
                default=[],
            )
            scored_payloads = [ScoredCandidate(payload, 0.0) for payload in payloads]
        for candidate in scored_payloads:
            payload = candidate.payload
            retrieved_map.setdefault(payload["id"], payload)
            table_id = payload["table_id"]
            table_vector_scores[table_id] = max(table_vector_scores.get(table_id, 0.0), candidate.score)

    retrieved = list(retrieved_map.values())
    logger.info(f"recall column count={len(retrieved)}")
    return {"retrieved_columns": retrieved, "table_candidates": retrieved, "table_vector_scores": table_vector_scores}
