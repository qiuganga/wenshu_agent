from app.agent.context import DataAgentContext
from app.agent.state import ColumnInfoState, TableInfoState
from app.security.sql_access import SQLAccessCheck, sql_access_controller


async def expand_one_hop(
    seeds: list[TableInfoState],
    *,
    foreign_keys: dict[str, str],
    database: str,
    context: DataAgentContext,
    limit: int,
) -> list[TableInfoState]:
    """Add authorized key metadata for declared neighbors, preferring shared neighbors."""
    seed_columns = {t["name"]: {c["name"] for c in t.get("columns", [])} for t in seeds}
    links: dict[str, dict[str, set[tuple[str, str]]]] = {}
    for source, target in foreign_keys.items():
        db, src, src_col = source.split(".")
        if db != database:
            continue
        dst, dst_col = target.split(".")
        for a, ac, b, bc in ((src, src_col, dst, dst_col), (dst, dst_col, src, src_col)):
            if ac not in seed_columns.get(a, set()) or b in seed_columns:
                continue
            access = SQLAccessCheck("SELECT", [a, b], {a: [ac], b: [bc]}, database)
            if sql_access_controller.check(context["security_context"], access).allowed:
                links.setdefault(b, {}).setdefault(a, set()).add((bc, ac))

    repo = context["meta_mysql_repository"]
    added: list[TableInfoState] = []
    for name in sorted(links, key=lambda n: (-len(links[n]), n))[:limit]:
        table = await repo.get_table_info_by_id(name)
        if table is None or table.name != name:
            continue
        references: dict[str, list[str]] = {}
        for anchor, pairs in links[name].items():
            for neighbor_key, anchor_key in pairs:
                references.setdefault(neighbor_key, []).append(f"{anchor}.{anchor_key}")
        keys = await repo.get_key_columns_by_table_id(name)
        columns = [
            ColumnInfoState(
                name=k.name, type=k.type, role=k.role, description="Joins to: " + ", ".join(sorted(references[k.name]))
            )
            for k in sorted(keys, key=lambda k: k.name)
            if k.name in references
        ]
        if columns:
            added.append(TableInfoState(name=name, role=table.role, description=table.description, columns=columns))
    return added
