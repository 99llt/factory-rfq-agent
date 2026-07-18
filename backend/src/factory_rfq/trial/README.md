# Standalone Demo worker workspace

This module is the durable queued-worker kernel reused by the standalone customer
Demo without granting the Agent authority over the RFQ aggregate. It does not
register a trial HTTP API or user interface.

The public application facade is `TrialWorkspace`:

1. `receive_customer_message` appends the redacted message and queues the
   customer-text work immediately, even when a drawing task is still running.
2. `settle_drawing_analyses` atomically freezes every attachment result and
   queues one idempotent drawing-completed follow-up work item.
3. `claim_next` uses revision-CAS so one work item is claimed once.
4. `begin_agent_run`, `record_node`, and `complete_agent_run` preserve the
   observable path, versions, tokens, evidence, candidate requirements and reply.
5. `evaluate_response` attaches a human label to one reply.
6. `replay` invokes a `ReplayRunner` in `dry_run` mode and appends no events.

`JsonlTrialEventStore` is an append-only, fail-closed adapter for the local
single-machine Demo. It uses a sibling lock file so the API and one Worker process
can share the log. `InMemoryTrialEventStore` is intended for tests.

Only already-redacted customer text may cross the boundary. Node summaries reject
credential and hidden-reasoning keys. Structured decision reasons and evidence
references are allowed; raw exception messages, secrets and chain-of-thought are
not.

`link_inquiry` only records a stable reference to the existing authoritative
inquiry. Owner tasks and candidate confirmations in this workspace are trial facts;
they never call or bypass `InquiryModule` commands.
