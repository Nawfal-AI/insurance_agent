# Architecture

## Request flow
1. `api/app.py`: authenticates `X-API-Key` → `Principal(user, role)`; request-id, latency, JSON access log, error mapping.
2. `service.py`: permission check, per-user rate limit, input guardrails (empty/oversize, injection flag), daily cost cap.
3. `agent/runner.py`: loop with hard bounds (`max_steps`, `run_token_budget`); LLM call with retries, backoff, **sticky fallback provider**.
4. Per tool call: unknown? → role allowed? → JSON-schema valid? → **approval needed? (pause)** → execute in a worker with timeout →
   sanitise output (embedded instructions removed) → record. Errors become model-visible `ERROR[stage]` observations, so the model can recover.
5. Final answer → `agent/formatting.py` (any raw JSON from a tool result becomes plain sentences) → `agent/verifier.py` → pass | one repair turn | safe fallback (the unverified text is only kept in the trace).
6. Persist run (+ transient state if pending), emit metrics (Prometheus + CloudWatch EMF), log a `run_failure` event with the root-cause span.

## Key decisions
| Decision | Why |
|-|-|
| Custom ~300-line agent loop instead of `create_react_agent` | Needed approval pause/resume, per-step budgets, typed failure stages and a verification gate; each is a few lines here and unit-testable with a scripted LLM. LangGraph interrupts could do the same, trade-off is a dependency vs. control. |
| Hybrid retrieval (dense + BM25 + RRF), titles embedded with bodies | Exact terms/ids (BM25) and paraphrase (dense) fail differently; an early retrieval bug showed that title text matters. |
| Persisted index with corpus+embedder fingerprint | Rebuilt only when inputs change; baked into the image so containers start read-only and offline. |
| Verifier as code, not prompt | Three rounds of prompt tuning only traded one failure mode for another, so grounding is checked by code. |
| Role-filtered tool list | The model can't call (or be injected into calling) what it is never shown; server re-checks anyway. |
| Four-eyes approvals, idempotency keys on writes | Humans gate side effects; retries can't double-write. |
| Spans in SQLite **and** JSON logs | SQLite for the `/v1/traces` API and SLO windows; logs/EMF for durable, queryable history in CloudWatch. |
| SQLite store, 1 task | Simplicity now; the interface is small enough to swap for Postgres. |

## Failure stages (metric label, trace field, runbook key)
`input_rejected rate_limited budget_exceeded llm_error llm_timeout tool_unknown permission_denied invalid_args tool_error
tool_timeout upstream_error circuit_open retrieval_empty grounding_failed approval_rejected max_steps output_blocked internal_error`

## Data
* Unstructured: `data/corpus/*.md|txt|pdf` → chunks (140 words, 25 overlap) → embeddings + BM25. Citation key = `doc_id#n`.
* Structured: `data/structured/claims.csv` validated by `structured.py` (typed, pattern/enum/date/uniqueness checks, row-level error report); served by the mock claims API; `glossary.json`.
