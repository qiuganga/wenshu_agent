# Governed Metrics and Clarification

## Metric contracts

Inspired by [GROUND](https://arxiv.org/abs/2608.26157), a deployment can set
`agent.metric_contracts` to map exact catalog metric names to reviewed SQL
definitions. A definition is a flat SELECT with one aggregate from one
physical fact table and optional mandatory WHERE clauses. The example config
defines demo GMV and AOV; the default empty map preserves existing deployments.
Do not copy demo formulas to production without business review.

For metrics selected in a query plan, generation and correction receive these
definitions. After the existing SQL whitelist and permissions checks but before
database validation or execution, the verifier checks the fact table, exact
aggregate expressions, required AND predicates, and projection/grouping shape.
Joins may only be direct many-to-one links from the fact table to declared
dimension keys in `agent.metric_many_to_one_joins`. Verify the destination
key's uniqueness in the warehouse before declaring it. The verifier supports
simple SELECTs with explicit joins; it is not general SQL equivalence or a
replacement for permissions. In particular, it does not infer metric intent
independently of the plan or enforce every possible business dimension/filter.
Violations use the existing bounded correction path; changes to rule definitions
also change answer-cache identity.

## Contrastive clarification

Inspired by [DisGuAD](https://arxiv.org/abs/2611.21645), the planner can attach
up to three compact metric/period interpretations to an existing ASK decision.
The responder looks for a pair that differs on exactly one supported axis.
Metric choices must be catalog-backed and readable by the caller; time choices
are fixed enumerations. It asks one question using those choices, otherwise it
uses the original generic template. It does not run SQL, call the model a second
time, or introduce conversation persistence.
