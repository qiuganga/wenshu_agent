from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.nodes._recall_utils import recall_with_timeout
from app.agent.ranking.models import ScoredCandidate
from app.agent.state import DataAgentState
from app.core.logging import logger
from app.llm.gateway import llm_gateway as llm
from app.models.qdrant.metric_info_qdrant import MetricInfoQdrant


async def recall_metric(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    writer = runtime.stream_writer
    writer({"event": "stage", "node": "recall_metric", "message": "Recalling metrics"})

    query = state["query"]
    keywords = state.get("keywords", [])
    embedding_client = runtime.context["embedding_client"]
    repository = runtime.context["metric_qdrant_repository"]

    expanded_keywords = await recall_with_timeout(
        llm.ainvoke_json("extend_keywords_for_metric_recall", {"query": query}),
        state=state,
        node="recall_metric",
        operation_name="keyword_expansion",
        default=[],
    )
    if not isinstance(expanded_keywords, list):
        expanded_keywords = []

    retrieved_map: dict[str, MetricInfoQdrant] = {}
    metric_vector_scores: dict[str, float] = {}
    for keyword in list(dict.fromkeys(keywords + [str(value) for value in expanded_keywords])):
        embedding = await recall_with_timeout(
            embedding_client.aembed_query(keyword),
            state=state,
            node="recall_metric",
            operation_name="embedding",
            default=[],
        )
        if not embedding:
            continue
        if hasattr(repository, "search_with_scores"):
            scored_payloads: list[ScoredCandidate[MetricInfoQdrant]] = await recall_with_timeout(
                repository.search_with_scores(embedding),
                state=state,
                node="recall_metric",
                operation_name="qdrant_search",
                default=[],
            )
        else:
            payloads: list[MetricInfoQdrant] = await recall_with_timeout(
                repository.search(embedding),
                state=state,
                node="recall_metric",
                operation_name="qdrant_search",
                default=[],
            )
            scored_payloads = [ScoredCandidate(payload, 0.0) for payload in payloads]
        for candidate in scored_payloads:
            payload = candidate.payload
            retrieved_map.setdefault(payload["id"], payload)
            metric_vector_scores[payload["name"]] = max(metric_vector_scores.get(payload["name"], 0.0), candidate.score)

    retrieved = list(retrieved_map.values())
    logger.info(f"recall metric count={len(retrieved)}")
    return {
        "retrieved_metrics": retrieved,
        "metric_candidates": retrieved,
        "metric_vector_scores": metric_vector_scores,
    }
