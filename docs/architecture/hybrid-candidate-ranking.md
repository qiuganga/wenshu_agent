# Hybrid Candidate Ranking

This document describes the table and metric filtering upgrade. The goal is to reduce candidate scope with
deterministic scoring before asking the LLM to rerank a constrained safe candidate list.

## Flow

Existing flow:

1. recall columns, values, and metrics
2. merge metadata
3. send candidates directly to the LLM
4. keep allowlisted LLM selections

New flow:

1. recall columns, values, and metrics
2. preserve safe vector similarity scores when repositories expose them
3. extract deterministic query requirements from existing state
4. score table and metric candidates
5. compute deterministic top-k and greedy requirement coverage
6. send only safe summaries to the LLM for constrained reranking
7. validate LLM output against deterministic candidates
8. fall back to deterministic ranking on timeout, parse failure, or provider failure

## Retrieval Scores

`search()` remains backward compatible and returns payloads only. `search_with_scores()` returns
`ScoredCandidate[payload]` with a normalized score in `[0, 1]`. Missing, NaN, and Infinity scores become `0`; the code
does not invent a high similarity score. The score is treated as similarity only because the current Qdrant collection
uses cosine distance in collection creation.

Embedding vectors are never written to State, checkpoints, logs, telemetry, or SSE.

## Adaptive Table Selection

The hybrid path adapts [ElbowHop](https://arxiv.org/abs/2611.20979) to the existing
column index. It uses the best recalled column score per table, **not** a new
embedding of every table in the warehouse. Two smoothed score curves determine
a per-query vector cutoff; lexical, alias, value and metric evidence can keep a
table below it. Unscored candidates are not discarded, and flat or absent scores
use the existing hybrid ranking. The deterministic top-k remains a hard ceiling.

After reranking, any remaining slots in `max_selected_tables` can hold one-hop
neighbors from explicitly configured foreign keys. Either direction is valid;
a neighbor linked to more distinct selected tables takes priority. Only approved
join keys and their join targets are added to the schema. No name-based guessing,
recursive traversal, new model call, or live warehouse schema scan is involved.

Under `agent.candidate_ranking`:

- `adaptive_table_retrieval: false` restores the previous shortlist and disables expansion.
- `elbow_alpha: 1.0` is the default; smaller values generally narrow the vector pool.
- `foreign_keys: {}` disables expansion independently. Populate it with verified
  `database.source_table.source_column: target_table.target_column` mappings
  for the same database; the example config provides the demo warehouse mappings.

For evaluation, compare the two settings on the same labeled questions with the
same selection caps and a cold cache. Measure required-table recall, candidate
count and SQL execution accuracy separately; the paper's benchmark gains are not
measurements on this project.

## Deterministic Features

Table scoring uses:

- table name and description matches
- column name, alias, and description matches
- vector similarity
- field requirement coverage
- value column matches
- metric column support
- role and relationship hints

Metric scoring uses:

- metric name, alias, and description matches
- vector similarity
- relevant column coverage
- selected table support

All scores are deterministic and use configured weights. Ties are sorted by total score, coverage, vector similarity,
and candidate name.

## Relationship Limits

`TableRelationshipGraph` supports confirmed relationships only. Same-named columns are not treated as confirmed
foreign keys. If no relationship metadata is available, ranking safely degrades instead of fabricating join paths.
Bridge tables must come from the confirmed relationship graph and still need downstream ACL and SQL validation.

## LLM Reranking

The LLM receives only safe summaries:

- candidate names
- role
- score bucket
- covered requirement count
- relationship summary
- reason codes

It does not receive raw retrieval payloads, sample values, ACL internals, user identity, tenant identity, embeddings,
SQL, or prompt history. The LLM can only reorder and select names from the deterministic top-k candidate list. Unknown
names, duplicates, and excessive selections are removed by code.

If reranking fails, the flow continues with `deterministic_fallback`.

## ACL Boundary

Ranking only decides relevance. It does not grant permission and does not replace SQL ACL, whitelist, or
`security_validate_sql`. The distinction is:

- `RELEVANCE_SELECTED`: ranking selected a candidate
- `PERMISSION_ALLOWED`: authorization allowed access
- `SQL_WHITELIST_ALLOWED`: final SQL validation allowed execution

These are separate controls.

## Current Limitations

- Relationship graph quality depends on real metadata availability.
- The current graph still keeps table and metric filter nodes structurally compatible with the existing flow.
- Metric selected-table support is best-effort because `filter_table` and `filter_metric` remain independent nodes in
  the existing LangGraph topology.
