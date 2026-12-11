from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ClarificationProbe(BaseModel):
    metric: str = Field(default="", max_length=80)
    period: Literal["", "this_month", "last_month", "this_quarter", "last_quarter", "this_year", "last_year"] = ""


class QueryPlan(BaseModel):
    action: Literal["answer", "ask", "refuse"] = "answer"
    clarification_topic: Literal["metric", "period", "comparison", "entity", "scope"] = "scope"
    clarification_probes: list[ClarificationProbe] = Field(default_factory=list, max_length=3)
    intent: str = ""
    tables: list[str] = Field(default_factory=list)
    dimensions: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    filters: list[str] = Field(default_factory=list)
    group_by: list[str] = Field(default_factory=list)
    order_by: list[str] = Field(default_factory=list)
    limit: int | None = None
    assumptions: list[str] = Field(default_factory=list)
    reference_example_ids: list[str] = Field(default_factory=list, max_length=2)


class SQLGenerationResult(BaseModel):
    sql: str = Field(min_length=1)


class TableSelectionResult(BaseModel):
    selected_tables: list[str] = Field(default_factory=list)


class MetricSelectionResult(BaseModel):
    selected_metrics: list[str] = Field(default_factory=list)
