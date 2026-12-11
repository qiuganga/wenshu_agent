# Offline Evaluation

This directory contains a lightweight fake evaluation suite for CI and interview demos. It does not call a real LLM and does not connect to production databases.

Run smoke cases:

```powershell
uv run python -m evals.run_evaluation --smoke
```

Run all demo cases:

```powershell
uv run python -m evals.run_evaluation
```

The smoke suite checks the shape and security of canned SQL only. Metrics that
require model or database execution are null.

## Verified execution and regression

Run the self-contained SQLite demonstration:

```powershell
uv run python -m evals.verified --demo
```

For project evaluation, use a static, sanitized SQLite snapshot, reviewed
question/action/SQL labels, and independently recorded predictions:

```powershell
uv run python -m evals.verified --suite cases.json --predictions predictions.json --snapshot fixture.sqlite --output current.json
uv run python -m evals.verified --suite cases.json --predictions predictions.json --snapshot fixture.sqlite --snapshot counterexample.sqlite
```

The [example labels](verified_cases.json) use `answer`, `ask`, and `refuse`
from [FINCH 2.0](https://arxiv.org/abs/2612.14463). Provide reference SQL only
for answer cases. Online, ask/refuse stop before SQL and use the existing SSE
`result` event with an `action` field. Clarification asks for a complete,
updated question; it does not add server-side conversation history.

Following [Cortex Analyst evaluations](https://docs.snowflake.com/en/user-guide/snowflake-cortex/cortex-analyst-evaluations),
record predictions without showing the model the gold SQL. In-process
`EvaluationRunner` holds out examples whose questions match the suite after
case and whitespace normalization and bypasses the query cache. Keep
paraphrases of suite questions out of the example library as well. When
recording predictions elsewhere, enforce the holdout there. For verified
execution, supply SQLite-compatible SQL and finalized snapshots with no
unmerged WAL. Following [Distilled Test Suites](https://arxiv.org/abs/2010.02840),
repeat `--snapshot` to catch accidental matches with independent fixtures.
Each answer must match on every snapshot; `snapshot_result_matches` follows
argument order. Consensus metrics report the worst signal across snapshots.
Append `--baseline baseline.json` to list case IDs that regressed; comparison
requires the same dataset and ordered snapshot hashes. A failing case
causes a nonzero exit; verification time is not online model latency.

For retrieval diagnosis, record `shown_tables` per prediction from the actual
generator prompt context. Inspired by
[Credit Without Context](https://arxiv.org/abs/2612.11688), the report separates
required-table recall, out-of-context references, and result matches that also
use only shown tables. This is the table-level check, not the paper's
identifier rekeying or literal check. Grounded result accuracy only covers cases
with supplied context, so read it with `grounding_case_count`. An explicit empty
list means no tables were shown; an omitted list means the evidence is unknown.
The in-process evaluator captures the generator's selected tables without
enabling public SQL exposure.

[Example predictions](demo_predictions.json) can optionally include 2 to 16
independently sampled SQL attempts (`null` for failures). The offline report
implements the execution agreement and clause entropy signals from
[SQLConsensus](https://arxiv.org/abs/2612.05176). It compares execution
row sets to the primary SQL, not to the reference; empty results and failures
do not agree. Clause comparison uses conservative SQLGlot syntax forms; it
does not prove equivalence or include the paper's model-logprob verifier.
These signals are not calibrated probabilities and do not change production
answers. The snapshot runner limits each query to 1,000 rows and a one-second
execution budget. It does not connect to production or to Snowflake.
