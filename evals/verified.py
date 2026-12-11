"""Compare recorded predictions against verified questions on an isolated snapshot."""

import argparse
import hashlib
import json
import sqlite3
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.evaluation.dataset import EvaluationDataset, load_evaluation_dataset
from app.evaluation.verified_sql import consensus, matches_reference, observe, open_snapshot

HERE = Path(__file__).parent


class Prediction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["answer", "ask", "refuse"]
    sql: str | None = Field(default=None, max_length=8192)
    samples: list[str | None] = Field(default_factory=list, max_length=16)


def evaluate(dataset: EvaluationDataset, predictions: dict[str, Prediction], snapshot: Path) -> dict:
    if not dataset.cases or predictions.keys() - {c.id for c in dataset.cases}:
        raise ValueError("empty suite or unknown prediction IDs")
    rows = {}
    with snapshot.open("rb") as file:
        snapshot_hash = hashlib.file_digest(file, "sha256").hexdigest()
    with open_snapshot(snapshot) as db:
        for case in dataset.cases:
            start = time.perf_counter()
            pred = predictions.get(case.id)
            action_ok = bool(pred and pred.action == case.expected_action)
            row = {"action_match": action_ok, "passed": action_ok, "expected_action": case.expected_action}
            if case.expected_action == "answer":
                reference = observe(db, case.expected_sql)
                if reference is None:
                    raise ValueError(f"invalid or over-budget verified SQL for {case.id}")
                primary = observe(db, pred.sql) if pred and pred.action == "answer" else None
                matched = matches_reference(primary, reference)
                row.update(result_match=matched, passed=action_ok and matched)
                if pred and pred.action == "answer" and len(pred.samples) >= 2:
                    row.update(consensus(primary, [observe(db, sql) for sql in pred.samples]))
            elif pred and (pred.sql or pred.samples):
                row["passed"] = False
            row["verification_ms"] = round((time.perf_counter() - start) * 1000, 2)
            rows[case.id] = row
    answer_rows = [r for r in rows.values() if "result_match" in r]
    return {
        "format_version": 1,
        "dataset_hash": dataset.dataset_hash,
        "snapshot_hash": snapshot_hash,
        "case_count": len(rows),
        "action_recall": {
            a: sum(r["action_match"] is True for r in rows.values() if r["expected_action"] == a) / n
            for a in ("answer", "ask", "refuse")
            if (n := sum(r["expected_action"] == a for r in rows.values()))
        },
        "verified_result_accuracy": sum(r["result_match"] is True for r in answer_rows) / len(answer_rows)
        if answer_rows
        else None,
        "cases": rows,
    }


def regressions(baseline: dict, current: dict) -> list[str]:
    if (
        any(baseline.get(k) != current[k] for k in ("format_version", "dataset_hash", "snapshot_hash"))
        or baseline["cases"].keys() != current["cases"].keys()
    ):
        raise ValueError("incompatible baseline: suite, snapshot or report version changed")
    return sorted(
        key for key, row in baseline["cases"].items() if row["passed"] and not current["cases"][key]["passed"]
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--suite", type=Path)
    parser.add_argument("--predictions", type=Path)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    inputs = (args.suite, args.predictions, args.snapshot)
    if (args.demo and any(inputs)) or (not args.demo and not all(inputs)):
        parser.error("choose --demo or supply --suite, --predictions and --snapshot")
    with TemporaryDirectory() as tmp:
        if args.demo:
            args.suite, args.predictions = HERE / "verified_cases.json", HERE / "demo_predictions.json"
            args.snapshot = Path(tmp) / "demo.sqlite"
            db = sqlite3.connect(args.snapshot)
            try:
                db.executescript("CREATE TABLE sales(amount INTEGER); INSERT INTO sales VALUES (10),(10),(20);")
            finally:
                db.close()
        dataset = load_evaluation_dataset(args.suite)
        predictions = TypeAdapter(dict[str, Prediction]).validate_json(args.predictions.read_bytes())
        report = evaluate(dataset, predictions, args.snapshot)
    if args.baseline:
        report["regressions"] = regressions(json.loads(args.baseline.read_text(encoding="utf-8")), report)
    output = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    print(output)
    return int(not all(r["passed"] for r in report["cases"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
