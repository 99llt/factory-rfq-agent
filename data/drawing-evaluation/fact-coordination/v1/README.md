# Fact coordination gold set v1

This dataset evaluates only the deterministic drawing fact coordinator. It is
not sent to a vision model or language model. Every JSONL record pins the policy
version, source observations, expected relationship, and expected review issue.

The set covers normalization, approved complementary processes, explicit
feature scope, unresolved scope, cross-attachment differences, and true
quote-impacting conflicts. It also pins common English/Chinese surface-treatment
aliases and the conservative rule that a large drawing-view box containing a
small callout does not by itself prove they describe the same feature.

Runtime latency is benchmarked after the file has been loaded. The promotion
gate uses five 100-observation cohorts: homogeneous text, cross-attachment,
explicit subjects, spatial bounding boxes, and surface treatments. Its reported
`p95_ms` is the worst cohort p95, so every cohort must independently pass the
configured limit.
