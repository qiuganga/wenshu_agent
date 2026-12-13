"""Deterministic metric and grouping definitions for the demo order warehouse."""

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from app.config.app_config import app_config

Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]*$")]
Aliases = Annotated[list[Annotated[str, Field(min_length=1)]], Field(min_length=1)]


class Definition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Metric(Definition):
    aliases: Aliases
    aggregate: Literal["SUM", "AVG", "COUNT"]
    column: Identifier


class Dimension(Definition):
    aliases: Aliases
    table: Identifier
    column: Identifier
    key: Identifier


class VerifiedQuery(Definition):
    question: str = Field(min_length=1, max_length=128)
    metric: Identifier
    dimension: Identifier | None = None


class Catalog(Definition):
    version: Literal[1]
    metrics: dict[Identifier, Metric]
    dimensions: dict[Identifier, Dimension]
    verified_queries: list[VerifiedQuery]


def _load_catalog() -> Catalog:
    path = Path(__file__).parents[2] / "conf" / "business_semantics.yaml"
    catalog = Catalog.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    for item in catalog.verified_queries:
        if item.metric not in catalog.metrics or (item.dimension and item.dimension not in catalog.dimensions):
            raise ValueError("Unknown identifier in verified query catalog")
    return catalog


CATALOG = _load_catalog()
REVISION = hashlib.sha256(CATALOG.model_dump_json().encode()).hexdigest()


def _aliases(entries: dict[str, Metric] | dict[str, Dimension]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for name, entry in entries.items():
        for alias in entry.aliases:
            if mapping.setdefault(alias.lower(), name) != name:
                raise ValueError("Ambiguous alias in business catalog")
    return mapping


_METRICS = _aliases(CATALOG.metrics)
_DIMS = _aliases(CATALOG.dimensions)
_METRIC = re.compile(
    "|".join(
        rf"(?<![a-z0-9_]){re.escape(alias)}(?![a-z0-9_])" if alias.isascii() else re.escape(alias)
        for alias in sorted(_METRICS, key=len, reverse=True)
    )
)
_DIMENSION = "|".join(re.escape(alias) for alias in sorted(_DIMS, key=len, reverse=True))
_GROUP = re.compile(rf"(?:各个?|每个?|按|不同|分|哪个|哪些)({_DIMENSION})")
_EXTREME = re.compile(rf"(最高|最低|最多|最少)的?({_DIMENSION})")


@dataclass(frozen=True)
class Intent:
    metrics: tuple[str, ...] = ()
    dimensions: tuple[str, ...] = ()
    year: int | None = None
    clarification: str = ""
    direction: str = ""
    top_one: bool = False

    def required_columns(self) -> list[str]:
        columns = [f"fact_order.{CATALOG.metrics[name].column}" for name in self.metrics]
        for name in self.dimensions:
            dim = CATALOG.dimensions[name]
            columns.extend([f"fact_order.{dim.key}", f"{dim.table}.{dim.key}", f"{dim.table}.{dim.column}"])
        if self.year:
            columns.append("fact_order.date_id")
        return list(dict.fromkeys(columns))

    def required_tables(self) -> list[str]:
        return list(dict.fromkeys(column.split(".")[0] for column in self.required_columns()))


def resolve_intent(query: str, as_of: str | None = None) -> Intent:
    if not app_config.agent.business_semantics_enabled:
        return Intent()
    text = re.sub(r"\s+", "", query.lower())
    metrics = tuple(dict.fromkeys(_METRICS[m.group()] for m in _METRIC.finditer(text)))
    ambiguous = not metrics and re.search(r"销售情况|销售表现|销售数据|销售怎么样|销售统计|销售[?？。]?$", text)
    if not metrics and not ambiguous:
        return Intent()
    # Detailed rows and derived metrics do not share the simple aggregate contract.
    if re.search(r"明细|每笔|每一笔|逐笔|同比|环比|增长率|占比|中位数|累计|移动平均|每个订单|单笔", text):
        return Intent()
    dimensions = tuple(dict.fromkeys(_DIMS[m.group(1)] for m in _GROUP.finditer(text)))
    extreme = _EXTREME.search(text) if len(metrics) == 1 else None
    if extreme:
        dimensions = tuple(dict.fromkeys((*dimensions, _DIMS[extreme.group(2)])))
    years = re.findall(r"(?<!\d)(?:19|20)\d{2}(?=年)|去年|今年", text)
    year = None
    if len(years) == 1 and not re.search(r"月|季度|半年|至|以来|之前|之后|[-~～]", text):
        reference = date.fromisoformat(as_of).year if as_of else date.today().year
        year = int(years[0]) if years[0].isdigit() else reference - int(years[0] == "去年")
    if ambiguous:
        period = f"{year}年" if year else ""
        groups = "".join(f"各{CATALOG.dimensions[name].aliases[0]}" for name in dimensions)
        return Intent(
            clarification=(
                "请明确销售指标：销售额、销量、订单数，还是平均订单金额？"
                f"请保留原筛选条件重新提问，例如：查询{period}{groups}销售额，或查询{period}{groups}销量。"
            )
        )
    direction = ""
    if extreme:
        direction = "DESC" if extreme.group(1) in ("最高", "最多") else "ASC"
        return Intent(metrics, dimensions, year, direction=direction, top_one=True)
    if len(metrics) == 1 and dimensions:
        if "从高到低" in text or "从大到小" in text or "降序" in text:
            direction = "DESC"
        elif "从低到高" in text or "从小到大" in text or "升序" in text:
            direction = "ASC"
    return Intent(metrics, dimensions, year, direction=direction)
