from types import SimpleNamespace

import pytest

from app.agent import knowledge
from app.agent.schemas.query_plan import QueryPlan
from app.config.app_config import app_config


@pytest.fixture
def example(monkeypatch):
    monkeypatch.setattr(app_config.db_dw, "database", "test_dw")
    item = knowledge.ReferenceExample(
        database=app_config.db_dw.database,
        tenant="tenant-a",
        question="Total sales",
        sql="SELECT SUM(amount) FROM orders",
    )
    monkeypatch.setattr(knowledge, "load_examples", lambda: (item,))
    return item


def state():
    return {
        "query": "Total sales",
        "security_context": {"tenant_id": "tenant-a"},
        "table_infos": [{"name": "orders", "columns": [{"name": "amount"}]}],
    }


def test_discovery_does_not_expose_sql_and_expansion_requires_menu_and_selection(example):
    current = state()
    menu = knowledge.discover_examples(current)
    assert menu == [{"id": example.reference_id, "question": "Total sales", "sql_length": len(example.sql)}]
    current["query_plan"] = {"reference_example_ids": [example.reference_id]}
    assert knowledge.expand_examples(current) == []
    current["knowledge_example_menu"] = menu
    assert knowledge.expand_examples(current)[0]["sql"] == example.sql


@pytest.mark.parametrize("change", ["tenant", "database", "table", "column", "missing_context"])
def test_discovery_and_expansion_recheck_scope(monkeypatch, example, change):
    current = state()
    current["knowledge_example_menu"] = knowledge.discover_examples(current)
    current["query_plan"] = {"reference_example_ids": [example.reference_id]}
    if change == "tenant":
        current["security_context"] = {"tenant_id": "tenant-b"}
    elif change == "database":
        monkeypatch.setattr(app_config.db_dw, "database", "other-database")
    elif change == "table":
        current["table_infos"] = []
    elif change == "column":
        current["table_infos"][0]["columns"] = []
    else:
        current["security_context"] = {}
    assert knowledge.discover_examples(current) == []
    assert knowledge.expand_examples(current) == []


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM orders",
        "SELECT amount FROM orders; SELECT amount FROM orders",
        "SELECT * FROM orders",
        "SELECT secret FROM orders",
        "SELECT amount FROM other_db.orders",
        "SELECT amount FROM private_orders",
    ],
)
def test_out_of_scope_references_are_not_offered(monkeypatch, example, sql):
    monkeypatch.setattr(knowledge, "load_examples", lambda: (example.model_copy(update={"sql": sql}),))
    assert knowledge.discover_examples(state()) == []


def test_unknown_and_duplicate_ids_do_not_expand(example):
    current = state()
    current["knowledge_example_menu"] = knowledge.discover_examples(current)
    current["query_plan"] = {"reference_example_ids": ["invented", example.reference_id, example.reference_id]}
    assert len(knowledge.expand_examples(current)) == 1


def test_expand_is_bounded_to_two_references(monkeypatch, example):
    items = tuple(example.model_copy(update={"question": f"Question {i}"}) for i in range(5))
    monkeypatch.setattr(knowledge, "load_examples", lambda: items)
    current = state()
    current["knowledge_example_menu"] = knowledge.discover_examples(current)
    current["query_plan"] = {"reference_example_ids": [item.reference_id for item in items]}
    assert len(knowledge.expand_examples(current)) == 2


def test_knowledge_content_changes_cache_identity(monkeypatch):
    import app.cache.service as cache_module

    cache = cache_module.QueryCacheService.from_app_config()
    monkeypatch.setattr(cache_module, "knowledge_version", lambda: "version-one")
    first = cache.build_identity(query="sales", user_id="alice")
    monkeypatch.setattr(cache_module, "knowledge_version", lambda: "version-two")
    second = cache.build_identity(query="sales", user_id="alice")
    assert first.query_hash != second.query_hash


def test_loader_validates_file_and_missing_file_is_empty(monkeypatch, tmp_path):
    path = tmp_path / "examples.yaml"
    monkeypatch.setattr(knowledge, "KNOWLEDGE_PATH", path)
    knowledge.load_examples.cache_clear()
    try:
        assert knowledge.load_examples() == ()
        path.write_text("examples: invalid-list", encoding="utf-8")
        knowledge.load_examples.cache_clear()
        with pytest.raises(ValueError):
            knowledge.load_examples()
    finally:
        knowledge.load_examples.cache_clear()


def test_holdout_excludes_expansion_and_restores_scope(example):
    current = state()
    current["knowledge_example_menu"] = knowledge.discover_examples(current)
    current["query_plan"] = {"reference_example_ids": [example.reference_id]}
    with knowledge.hold_out_questions(["  TOTAL   SALES  "]):
        assert knowledge.evaluation_active()
        assert knowledge.discover_examples(current) == []
        assert knowledge.expand_examples(current) == []
    assert not knowledge.evaluation_active()
    assert len(knowledge.expand_examples(current)) == 1


@pytest.mark.asyncio
async def test_plan_selects_menu_then_generation_and_correction_expand(monkeypatch, example):
    import app.agent.nodes.correct_sql as correction
    import app.agent.nodes.generate_sql as generation
    import app.agent.nodes.plan_query as planning

    class Planner:
        async def ainvoke_structured(self, name, payload, schema, parser):
            assert example.sql not in payload["reference_example_menu"]
            assert "Total sales" in payload["reference_example_menu"]
            return QueryPlan(reference_example_ids=[example.reference_id, "invented"])

    monkeypatch.setattr(planning, "llm", Planner())
    current = state()
    runtime = SimpleNamespace(stream_writer=lambda event: None)
    current.update(await planning.plan_query(current, runtime))
    assert current["query_plan"]["reference_example_ids"] == [example.reference_id]
    received = []

    async def gateway(name, payload):
        received.append((name, payload["reference_examples"]))
        return example.sql

    monkeypatch.setattr(generation, "invoke_sql_gateway", gateway)
    monkeypatch.setattr(correction, "invoke_sql_gateway", gateway)
    await generation.generate_sql(current, runtime)
    await correction.correct_sql(current, runtime)
    assert [name for name, _ in received] == ["generate_sql", "correct_sql"]
    assert all(example.sql in payload for _, payload in received)
