from collections.abc import Iterable

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, traverse_scope


def physical_tables(sql: str | None, dialect: str) -> set[str] | None:
    if not sql:
        return None
    try:
        statements = parse(sql, read=dialect)
        if len(statements) != 1 or not isinstance(tree := statements[0], (exp.Select, exp.SetOperation)):
            return None
        scopes: list[Scope] = traverse_scope(tree)
        return {
            ".".join(part.name.casefold() for part in source.parts)
            for scope in scopes
            for _, source in scope.selected_sources.values()
            if isinstance(source, exp.Table)
        }
    except (SqlglotError, RecursionError):
        return None


def grounding_metrics(
    *, expected: Iterable[str], shown: Iterable[str], referenced: Iterable[str] | None
) -> dict[str, float]:
    gold = {table.casefold() for table in expected}
    supplied = {table.casefold() for table in shown}
    scores = {"required_table_recall": len(gold & supplied) / len(gold)} if gold else {}
    if referenced is not None:
        actual = {table.casefold() for table in referenced}
        scores["referenced_tables_grounded"] = float(actual <= supplied)
        scores["out_of_context_table_count"] = float(len(actual - supplied))
    return scores
