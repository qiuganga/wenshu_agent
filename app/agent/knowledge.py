from __future__ import annotations

import hashlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field
from sqlglot import exp, parse
from sqlglot.errors import ParseError

from app.agent.state import DataAgentState
from app.config.app_config import app_config

KNOWLEDGE_PATH = Path(__file__).resolve().parents[2] / "conf" / "sql_examples.yaml"
_held_out: ContextVar[frozenset[str] | None] = ContextVar("held_out_questions", default=None)


def _question_key(question: str) -> str:
    return " ".join(question.casefold().split())


@contextmanager
def hold_out_questions(questions: Iterable[str]) -> Iterator[None]:
    previous = _held_out.set(frozenset(map(_question_key, questions)))
    try:
        yield
    finally:
        _held_out.reset(previous)


def evaluation_active() -> bool:
    return _held_out.get() is not None


class ReferenceExample(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    database: str = Field(min_length=1)
    tenant: str = Field(min_length=1)
    question: str = Field(min_length=1, max_length=500)
    sql: str = Field(min_length=1, max_length=4000)

    @property
    def reference_id(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()[:24]


class KnowledgeFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    examples: list[ReferenceExample] = Field(default_factory=list, max_length=1000)


@lru_cache(maxsize=1)
def load_examples() -> tuple[ReferenceExample, ...]:
    if not KNOWLEDGE_PATH.exists():
        return ()
    if KNOWLEDGE_PATH.stat().st_size > 1_048_576:
        raise ValueError("SQL reference knowledge file exceeds 1 MiB")
    data = yaml.safe_load(KNOWLEDGE_PATH.read_text(encoding="utf-8")) or {}
    return tuple(KnowledgeFile.model_validate(data).examples)


def knowledge_version() -> str:
    records = load_examples()
    if not records:
        return ""
    return hashlib.sha256("\n".join(item.model_dump_json() for item in records).encode()).hexdigest()[:16]


def eligible_examples(state: DataAgentState) -> dict[str, ReferenceExample]:
    # Recheck scope at expansion time; restored plans are not authorization.
    context = state.get("security_context", {})
    tenant = context.get("tenant_id")
    if not tenant:
        return {}
    tables = {
        table["name"]: {column["name"] for column in table.get("columns", [])}
        for table in state.get("table_infos", [])
        if table.get("name")
    }
    allowed_columns = set().union(*tables.values()) if tables else set()
    eligible = {}
    for example in load_examples():
        if _question_key(example.question) in (_held_out.get() or ()):
            continue
        if example.database != app_config.db_dw.database or example.tenant != tenant:
            continue
        try:
            statements = parse(example.sql, read="mysql")
        except ParseError:
            continue
        if len(statements) != 1 or not isinstance(statements[0], exp.Select):
            continue
        tree = statements[0]
        referenced = list(tree.find_all(exp.Table))
        if not referenced or any(table.db or table.catalog or table.name not in tables for table in referenced):
            continue
        if tree.find(exp.Star) or any(column.name not in allowed_columns for column in tree.find_all(exp.Column)):
            continue
        aliases = {table.alias_or_name: table.name for table in referenced}
        if any(
            column.table and column.name not in tables.get(aliases.get(column.table, ""), set())
            for column in tree.find_all(exp.Column)
        ):
            continue
        eligible[example.reference_id] = example
    return eligible


def discover_examples(state: DataAgentState) -> list[dict[str, str | int]]:
    return [
        {"id": key, "question": item.question, "sql_length": len(item.sql)}
        for key, item in list(eligible_examples(state).items())[:8]
    ]


def expand_examples(state: DataAgentState) -> list[dict[str, str]]:
    menu = {item.get("id") for item in state.get("knowledge_example_menu", [])}
    selected = state.get("query_plan", {}).get("reference_example_ids", [])
    if not isinstance(selected, list):
        return []
    eligible = eligible_examples(state)
    result = []
    seen = set()
    for key in selected:
        if not isinstance(key, str) or key not in menu or key not in eligible or key in seen:
            continue
        seen.add(key)
        item = eligible[key]
        result.append({"id": key, "question": item.question, "sql": item.sql})
        if len(result) == 2:
            break
    return result
