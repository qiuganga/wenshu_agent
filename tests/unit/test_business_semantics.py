import sqlite3
from pathlib import Path

import pytest
import yaml
from sqlglot import exp, parse

from app.agent.semantic_validation import semantic_mismatch
from app.agent.semantics import CATALOG, Intent, resolve_intent
from app.agent.verified_queries import business_context, compile_example
from app.cache.service import QueryCacheService
from app.config.app_config import app_config
from app.config.meta_config import load_meta_config
from app.security.sql_security import validate_readonly_sql


@pytest.fixture(scope="module")
def schema():
    return {t.name: {c.name for c in t.columns} for t in load_meta_config("conf/meta_config.yaml").tables}


@pytest.fixture(scope="module")
def db():
    connection = sqlite3.connect(":memory:")
    connection.executescript("""
        CREATE TABLE fact_order(order_id INT,order_amount REAL,order_quantity INT,
                                region_id INT,customer_id INT,product_id INT,date_id INT);
        CREATE TABLE dim_region(region_id INT,region_name TEXT,province TEXT);
        CREATE TABLE dim_customer(customer_id INT,member_level TEXT);
        CREATE TABLE dim_product(product_id INT,product_name TEXT,brand TEXT,category TEXT);
        INSERT INTO fact_order VALUES (1,12,3,1,1,1,20250101),(2,8,1,1,1,1,20250102),(3,7,5,2,2,2,20240101);
        INSERT INTO dim_region VALUES (1,'A','A'),(2,'B','B');
        INSERT INTO dim_customer VALUES (1,'A'),(2,'B');
        INSERT INTO dim_product VALUES (1,'A','A','A'),(2,'B','B','B');
    """)
    yield connection
    connection.close()


@pytest.mark.parametrize("recipe", CATALOG.verified_queries, ids=lambda r: r.question)
def test_verified_queries_match_declared_schema_and_reference_results(recipe, schema, db):
    sql = compile_example(recipe)
    intent = resolve_intent(recipe.question)
    assert intent.metrics == (recipe.metric,)
    assert intent.dimensions == ((recipe.dimension,) if recipe.dimension else ())
    normalized = validate_readonly_sql(sql, set(schema), schema).normalized_sql
    assert semantic_mismatch(normalized, intent) is None
    rows = db.execute(normalized).fetchall()
    if recipe.dimension:
        expected = {"GMV": [20, 7], "AOV": [10, 7], "orders": [2, 1], "units": [4, 5]}[recipe.metric]
        assert sorted(rows) == [("A", expected[0]), ("B", expected[1])]
    else:
        assert rows == [({"GMV": 27, "AOV": 9, "orders": 3, "units": 9}[recipe.metric],)]


def test_intent_aliases_date_anchor_and_opt_out(monkeypatch):
    assert resolve_intent("去年按商品类别统计平均订单金额", "2026-01-01") == Intent(("AOV",), ("category",), 2025)
    assert resolve_intent("各地区gmv和销量").metrics == ("GMV", "units")
    assert resolve_intent("2024年和2025年的销售额").year is None
    assert resolve_intent("每笔订单金额明细") == Intent()
    assert resolve_intent("各地区销售情况").clarification
    monkeypatch.setattr(app_config.agent, "business_semantics_enabled", False)
    assert resolve_intent("各地区销售情况") == resolve_intent("销售额") == Intent()


def test_prompt_grounds_exact_recipe_only_within_candidates(schema):
    tables = [{"name": name, "columns": [{"name": c} for c in cols]} for name, cols in schema.items()]
    state = {"query": "查询2025年各地区销售额", "table_infos": tables}
    data = yaml.safe_load(business_context(state))
    assert data["metrics"] == {"GMV": "SUM(fact_order.order_amount)"}
    assert data["example"]["question"] == "查询各地区销售额"
    assert "20250101" in data["time_filter"]
    assert "example" not in yaml.safe_load(business_context(state, examples=False))
    assert "example" not in yaml.safe_load(business_context({**state, "query": "各地区销售额和销量"}))
    assert business_context({**state, "table_infos": [t for t in tables if t["name"] != "dim_region"]}) == "{}"
    assert business_context({**state, "table_infos": []}) == "{}"


@pytest.mark.parametrize(
    "change",
    [
        ("SUM(o.order_amount)", "AVG(o.order_amount)"),
        ("SUM(o.order_amount)", "SUM(o.order_quantity)"),
        ("SUM(o.order_amount)", "SUM(DISTINCT o.order_amount)"),
        ("SUM(o.order_amount)", "AVG(o.order_quantity) + SUM(o.order_amount)"),
        ("d.region_name", "d.province"),
        ("GROUP BY d.region_name", ""),
        ("o.region_id = d.region_id", "o.product_id = d.region_id"),
        ("20250101", "20240101"),
        ("WHERE o.date_id BETWEEN 20250101 AND 20251231", ""),
        ("20251231", "20251231 OR 1=1"),
    ],
)
def test_mismatched_sql_rejected_without_echoing_sql(change):
    sql = (
        "SELECT d.region_name,SUM(o.order_amount) FROM fact_order o "
        "JOIN dim_region d ON o.region_id = d.region_id "
        "WHERE o.date_id BETWEEN 20250101 AND 20251231 GROUP BY d.region_name"
    )
    intent = resolve_intent("查询 2025 年各地区销售额")
    assert semantic_mismatch(sql, intent) is None
    reason = semantic_mismatch(sql.replace(*change), intent)
    assert reason and "SELECT" not in reason and "20240101" not in reason


def test_valid_calendar_filters_and_aliases():
    intent = resolve_intent("今年销售额", "2025-10-31")
    for clause in [
        "WHERE f.date_id >= 20250101 AND f.date_id < 20260101",
        "JOIN dim_date t ON t.date_id=f.date_id WHERE t.year=2025",
    ]:
        assert (
            semantic_mismatch("SELECT ROUND(SUM(f.order_amount),2) AS total FROM fact_order f " + clause, intent)
            is None
        )


def test_year_and_descending_metric_order():
    intent = resolve_intent("查询2024年各地区销售额，并按销售额从高到低排序")
    sql = (
        "SELECT d.region_name, SUM(o.order_amount) AS sales FROM fact_order o "
        "JOIN dim_region d ON d.region_id=o.region_id "
        "WHERE o.date_id BETWEEN 20240101 AND 20241231 GROUP BY d.region_name"
    )
    assert semantic_mismatch(sql, intent)
    for key in ["sales", "SUM(o.order_amount)", "2"]:
        assert semantic_mismatch(sql + " ORDER BY " + key + " DESC", intent) is None
    assert semantic_mismatch(sql + " ORDER BY sales ASC", intent)
    assert semantic_mismatch(sql + " ORDER BY d.region_name DESC", intent)


def test_top_region_on_repository_demo_orders():
    intent = resolve_intent("查询销售额最高的地区")
    assert intent.dimensions == ("region",)
    assert intent.direction == "DESC" and intent.top_one
    recipe = next(q for q in CATALOG.verified_queries if q.metric == "GMV" and q.dimension == "region")
    ranked = compile_example(recipe) + " ORDER BY GMV DESC"
    assert semantic_mismatch(ranked, intent)
    assert semantic_mismatch(ranked + " LIMIT 1 OFFSET 2", intent)
    sql = ranked + " LIMIT 1"
    assert semantic_mismatch(sql, intent) is None
    connection = sqlite3.connect(":memory:")
    try:
        # Import only the two fixture tables into a disposable local database.
        script = Path("docker/mysql/dw.sql").read_text(encoding="utf-8")
        for stmt in parse(script, read="mysql"):
            if not isinstance(stmt, exp.Create | exp.Insert):
                continue
            table = stmt.find(exp.Table)
            if table and table.name in {"dim_region", "fact_order"}:
                connection.execute(stmt.sql(dialect="sqlite"))
        assert connection.execute(sql).fetchall() == [("华东", 107373.0)]
    finally:
        connection.close()


def test_semantic_cache_scope_isolated_by_metric_group_and_year():
    cache = QueryCacheService.from_app_config()
    questions = ["各地区销售额", "各地区销量", "各品牌销售额", "2024年各地区销售额", "2025年各地区销售额"]
    assert len({cache.build_identity(query=q, user_id="u").scope_hash for q in questions}) == len(questions)
