"""Conservative business checks for configured, single-fact aggregate metrics."""

import hashlib
import json
from collections.abc import Iterable

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError

from app.config.app_config import app_config


def metric_rules_version() -> str:
    config = app_config.agent
    if not config.metric_contracts:
        return ""
    payload = json.dumps([config.metric_contracts, config.metric_many_to_one_joins], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def selected_contracts(names: Iterable[str]) -> dict[str, str]:
    wanted = {name.strip().casefold() for name in names}
    return {k: v for k, v in app_config.agent.metric_contracts.items() if k.casefold() in wanted}


def plan_with_contracts(plan: dict) -> dict:
    contracts = selected_contracts(plan.get("metrics", []))
    return {**plan, "metric_contracts": contracts} if contracts else plan


def _select(sql: str, dialect: str) -> exp.Select:
    statements = parse(sql, read=dialect)
    if len(statements) != 1 or not isinstance(tree := statements[0], exp.Select):
        raise ValueError("expected one SELECT")
    if sum(1 for _ in tree.find_all(exp.Query)) != 1 or tree.find(exp.Window) or tree.args.get("distinct"):
        raise ValueError("expected a flat aggregate query without windows or top-level DISTINCT")
    return tree


def _table(node: exp.Expression | None) -> exp.Table:
    if not isinstance(node, exp.Table) or not isinstance(node.this, exp.Identifier) or node.db or node.catalog:
        raise ValueError("expected an unqualified physical table")
    return node


def _base(tree: exp.Select) -> exp.Table:
    source = tree.args.get("from_")
    return _table(source.this if source else None)


def _form(node: exp.Expr, aliases: dict[str, str], dialect: str) -> str:
    node = node.copy().unnest()
    for col in node.find_all(exp.Column):
        owner = (
            aliases.get(col.table.casefold())
            if col.table
            else next(iter(aliases.values()))
            if len(aliases) == 1
            else None
        )
        if owner is None or col.args.get("db") or col.args.get("catalog"):
            raise ValueError("metric expressions require unambiguous table-qualified columns")
        col.set("table", exp.to_identifier(owner))
        col.set("this", exp.to_identifier(col.name.casefold()))
    return node.sql(dialect=dialect, normalize=True, comments=False)


def _filters(tree: exp.Select, aliases: dict[str, str], dialect: str) -> set[str]:
    where = tree.args.get("where")
    if where is None:
        return set()
    return (
        {_form(term, aliases, dialect) for term in where.this.unnest().flatten()}
        if isinstance(where.this.unnest(), exp.And)
        else {_form(where.this, aliases, dialect)}
    )


def metric_contract_error(sql: str, contracts: dict[str, str], dialect: str) -> str | None:
    if not contracts:
        return None
    try:
        tree = _select(sql, dialect)
        base = _base(tree)
        fact = base.name.casefold()
        aliases = {base.alias_or_name.casefold(): fact}
        joins = app_config.agent.metric_many_to_one_joins
        for join in tree.args.get("joins") or ():
            dest = _table(join.this)
            alias, name = dest.alias_or_name.casefold(), dest.name.casefold()
            condition = join.args.get("on")
            if (
                name in aliases.values()
                or alias in aliases
                or join.side not in ("", "LEFT")
                or join.kind not in ("", "INNER", "OUTER")
                or join.method
                or not isinstance(condition, exp.EQ)
                or not all(isinstance(col, exp.Column) and col.table for col in (condition.this, condition.expression))
            ):
                raise ValueError("use a reviewed many-to-one join from the fact table")
            aliases[alias] = name
            a, b = (_form(col, aliases, dialect) for col in (condition.this, condition.expression))
            if not any(
                x.startswith(fact + ".") and y.startswith(name + ".") and joins.get(x) == y for x, y in ((a, b), (b, a))
            ):
                raise ValueError("use the configured many-to-one join keys")

        required_aggregates = set()
        for reference in contracts.values():
            ref = _select(reference, dialect)
            source = _base(ref)
            ref_aliases = {source.alias_or_name.casefold(): source.name.casefold()}
            if source.name.casefold() != fact or ref.args.get("joins") or len(ref.expressions) != 1:
                raise ValueError("use the metric's configured fact table")
            aggregate = ref.expressions[0].unalias().unnest()
            if not isinstance(aggregate, exp.AggFunc):
                raise ValueError("metric configuration must define one aggregate")
            required_aggregates.add(_form(aggregate, ref_aliases, dialect))
            if ref.args.get("where") and not _filters(ref, ref_aliases, dialect) <= _filters(tree, aliases, dialect):
                raise ValueError("apply the metric's required WHERE conditions as top-level conjuncts")

        projections = [p.unalias().unnest() for p in tree.expressions]
        actual = {_form(p, aliases, dialect) for p in projections if p.find(exp.AggFunc)}
        if actual != required_aggregates:
            raise ValueError("use the exact configured aggregate expressions as output columns")
        group = tree.args.get("group")
        if group and any(value for key, value in group.args.items() if key != "expressions"):
            raise ValueError("use a plain GROUP BY for governed metrics")
        grain = {_form(g, aliases, dialect) for g in group.expressions} if group else set()
        if grain != {_form(p, aliases, dialect) for p in projections if not p.find(exp.AggFunc)}:
            raise ValueError("group by exactly the projected non-metric dimensions")
    except (SqlglotError, RecursionError):
        return "Use a simple SELECT for governed metrics."
    except ValueError as exc:
        return str(exc)
    return None
