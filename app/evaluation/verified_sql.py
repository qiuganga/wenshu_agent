"""Execution-based checks on a trusted, offline SQLite evaluation snapshot."""

import math
import sqlite3
import time
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError

FUNCTIONS = frozenset(
    "abs avg cast coalesce count date ifnull length lower max min nullif round strftime sum upper".split()
)


def _authorize(op: int, name: str | None, arg: str | None, db: str | None, source: str | None) -> int:
    # COUNT(*) can emit a table read without a database or column name.
    if op == sqlite3.SQLITE_SELECT or (op == sqlite3.SQLITE_READ and (db == "main" or (db is None and arg == ""))):
        return sqlite3.SQLITE_OK
    if op == sqlite3.SQLITE_FUNCTION and (arg or "").lower() in FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


@contextmanager
def open_snapshot(path: Path) -> Iterator[sqlite3.Connection]:
    uri = path.resolve(strict=True).as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
        db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 8192)
        db.set_authorizer(_authorize)
        yield db


@dataclass
class Observation:
    rows: list[tuple]
    width: int
    ordered: bool
    clauses: dict[str, tuple[str, ...]]


def _clauses(tree: exp.Expression) -> dict[str, tuple[str, ...]]:
    clauses: dict[str, list[str]] = defaultdict(list)
    for query in tree.walk():
        if isinstance(query, exp.SetOperation):
            clauses["set"].append(f"{query.key}:{query.args.get('distinct')}")
        if not isinstance(query, (exp.Select, exp.SetOperation)):
            continue
        for key, value in query.args.items():
            if (
                key
                not in {
                    "expressions",
                    "distinct",
                    "from_",
                    "joins",
                    "where",
                    "group",
                    "having",
                    "order",
                    "limit",
                    "offset",
                    "with_",
                }
                or not value
            ):
                continue
            expressions = value if isinstance(value, list) else [value]
            clauses[key].extend(e.sql(dialect="sqlite", normalize=True, comments=False) for e in expressions)
    return {k: tuple(v) for k, v in clauses.items()}


def observe(db: sqlite3.Connection, sql: str | None) -> Observation | None:
    if not sql or len(sql) > 8192:
        return None
    try:
        statements = parse(sql, read="sqlite")
        if len(statements) != 1 or not isinstance(tree := statements[0], (exp.Select, exp.SetOperation)):
            return None
        deadline = time.monotonic() + 1
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        with closing(db.execute(sql)) as cur:
            rows = cur.fetchmany(1001)
            if len(rows) > 1000:
                return None
            return Observation(rows, len(cur.description), bool(tree.args.get("order")), _clauses(tree))
    except (sqlite3.Error, SqlglotError, RecursionError, ValueError):
        return None
    finally:
        db.set_progress_handler(None, 0)


def matches_reference(actual: Observation | None, reference: Observation) -> bool:
    if actual is None or actual.width != reference.width:
        return False
    if reference.ordered:
        return actual.rows == reference.rows
    return Counter(actual.rows) == Counter(reference.rows)


def consensus(primary: Observation | None, samples: Sequence[Observation | None]) -> dict[str, float]:
    """SQLConsensus equations 6 and 7; never use reference SQL or count the primary as a sample."""
    n = len(samples)
    if n < 2:
        return {}
    result_set = set(primary.rows) if primary else set()
    agree = [
        bool(primary and result_set and s and s.width == primary.width and set(s.rows) == result_set) for s in samples
    ]
    keys = {k for s in [primary, *samples] if s for k in s.clauses}
    worst = 0.0
    for key in keys:
        counts = Counter(s.clauses.get(key, ()) for s, yes in zip(samples, agree, strict=True) if yes and s)
        # Each disagreeing (including failed) execution is a distinct singleton.
        entropy = sum(-v / n * math.log(v / n) for v in counts.values()) + (n - sum(agree)) * math.log(n) / n
        worst = max(worst, entropy / math.log(n))
    return {"execution_agreement": sum(agree) / n, "clause_consistency": max(0.0, 1 - worst) if any(agree) else 0.0}
