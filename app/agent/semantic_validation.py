"""AST checks for the supported single-block order aggregates, after SQL authorization."""

from sqlglot import exp, parse_one

from app.agent.semantics import CATALOG, Intent

_SHAPE = "Use a single SELECT with direct aggregate projections."
_MEASURE = "Use the requested aggregate and fact column exactly as defined in the business context."
_GROUP = "Select and group by the requested dimension columns."
_JOIN = "Join each dimension directly to the order fact on its configured key."
_YEAR = "Filter the requested calendar year using the full date_id range or dim_date.year."
_ORDER = "Order by the requested aggregate or its output alias in the specified direction."


def _conjuncts(node: exp.Expr | None) -> list[exp.Expr]:
    if node is None:
        return []
    node = node.unnest()
    if isinstance(node, exp.And):
        return [part.unnest() for part in node.flatten()]
    return [node]


def _year_filter(where: exp.Expression | None, year: int, aliases: dict[str, str]) -> bool:
    if where is None:
        return False
    low, high, next_year = f"{year}0101", f"{year}1231", f"{year + 1}0101"
    start = end = False
    for predicate in _conjuncts(where.this):
        column = predicate.this
        if not isinstance(column, exp.Column):
            continue
        table = aliases.get(column.table.lower()) if column.table else None
        name = column.name.lower()
        if name == "year" and "dim_date" in aliases.values() and table in (None, "dim_date"):
            if isinstance(predicate, exp.EQ) and isinstance(predicate.expression, exp.Literal):
                if predicate.expression.this == str(year):
                    return True
        if name != "date_id" or table not in (None, "fact_order", "dim_date"):
            continue
        if isinstance(predicate, exp.Between):
            a, b = predicate.args["low"], predicate.args["high"]
            if isinstance(a, exp.Literal) and isinstance(b, exp.Literal) and (a.this, b.this) == (low, high):
                return True
        if isinstance(predicate.expression, exp.Literal):
            value = predicate.expression.this
            start |= isinstance(predicate, exp.GTE) and value == low
            end |= (isinstance(predicate, exp.LTE) and value == high) or (
                isinstance(predicate, exp.LT) and value == next_year
            )
    return start and end


def semantic_mismatch(sql: str, intent: Intent) -> str | None:
    if not intent.metrics:
        return None
    tree = parse_one(sql, read="mysql")
    if not isinstance(tree, exp.Select) or tree.find(exp.Subquery, exp.CTE, exp.Window):
        return _SHAPE
    tables = list(tree.find_all(exp.Table))
    aliases = {t.alias_or_name.lower(): t.name.lower() for t in tables}
    sources = set(aliases.values())
    if "fact_order" not in sources or len(sources) != len(tables) or len(aliases) != len(tables):
        return _JOIN
    keys = {dim.table: dim.key for dim in CATALOG.dimensions.values()}
    keys["dim_date"] = "date_id"
    connected = set()
    for join in tree.args.get("joins", []):
        for condition in _conjuncts(join.args.get("on")):
            if not isinstance(condition, exp.EQ):
                continue
            left, right = condition.this, condition.expression
            if not isinstance(left, exp.Column) or not isinstance(right, exp.Column):
                continue
            for fact, joined in ((left, right), (right, left)):
                target = aliases.get(joined.table.lower(), "")
                is_fact = aliases.get(fact.table.lower()) == "fact_order"
                if is_fact and fact.name.lower() == joined.name.lower() == keys.get(target):
                    connected.add(target)
    if connected != sources - {"fact_order"}:
        return _JOIN

    projections = [item.unalias().unnest() for item in tree.expressions]
    expected = {(CATALOG.metrics[m].aggregate, CATALOG.metrics[m].column) for m in intent.metrics}
    actual = set()
    for item in projections:
        if isinstance(item, exp.Round):
            item = item.this
        if isinstance(item, exp.Column):
            continue
        if not isinstance(item, exp.Sum | exp.Avg | exp.Count):
            return _MEASURE
        arg = item.this
        if isinstance(item, exp.Count) and isinstance(arg, exp.Star):
            actual.add(("COUNT", "order_id"))
        elif isinstance(arg, exp.Column) and (not arg.table or aliases.get(arg.table.lower()) == "fact_order"):
            actual.add((item.key.upper(), arg.name.lower()))
        else:
            return _MEASURE
    if actual != expected:
        return _MEASURE

    group = tree.args.get("group")
    for name in intent.dimensions:
        dim = CATALOG.dimensions[name]
        if dim.table not in sources or group is None:
            return _GROUP
        for expressions in (projections, group.expressions):
            if not any(
                isinstance(col, exp.Column)
                and col.name.lower() == dim.column
                and (not col.table or aliases.get(col.table.lower()) == dim.table)
                for col in expressions
            ):
                return _GROUP
    if intent.year and not _year_filter(tree.args.get("where"), intent.year, aliases):
        return _YEAR
    if intent.top_one:
        limit = tree.args.get("limit")
        if (
            not limit
            or not isinstance(limit.expression, exp.Literal)
            or limit.expression.this != "1"
            or tree.args.get("offset")
        ):
            return "Return only the first ranked group with LIMIT 1 and no offset."
    if intent.direction:
        order = tree.args.get("order")
        if not order or not order.expressions:
            return _ORDER
        first = order.expressions[0]
        if bool(first.args.get("desc")) != (intent.direction == "DESC"):
            return _ORDER
        target = first.this
        for index, projection in enumerate(tree.expressions, 1):
            if not projection.find(exp.AggFunc):
                continue
            if (
                target == projection.unalias()
                or (
                    isinstance(target, exp.Column)
                    and not target.table
                    and projection.alias.lower() == target.name.lower()
                )
                or (isinstance(target, exp.Literal) and not target.is_string and target.this == str(index))
            ):
                break
        else:
            return _ORDER
    return None
