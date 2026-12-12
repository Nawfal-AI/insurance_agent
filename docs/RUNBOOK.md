# Runbook

## Find why a run failed (trace → root cause)
1. Dashboard widget *Failures traced to their source*, or `python scripts/trace_view.py failures`.
2. `GET /v1/traces/{trace_id}` (supervisor/admin) or `python scripts/trace_view.py <trace_id>`: the tree marks the root cause with `<= ROOT CAUSE`.
3. Map the stage:

| stage / root-cause span | Meaning | First action |
|-|-|-|
| `llm.call` llm_error / llm_timeout | provider down, key invalid, rate limit | check provider status & key; confirm `llm.fallback_provider` |
| `http.request` upstream_error / circuit_open | claims or FX API failing | check upstream; breaker re-probes after cooldown; tools degrade, runs still answer |
| `tool.*` invalid_args | model sent bad arguments | usually benign; frequent ⇒ tool description/schema unclear |
| `tool.*` permission_denied | model called a tool the role can't use | investigate: possible injection (see `guardrail_events_total`) |
| `verify` grounding_failed | answer failed citation/number check after repair | open trace: `verify.attrs.issues`; retrieval miss? prompt/model regression? |
| `run` max_steps / budget_exceeded | loop not converging | inspect repeated tool calls; tune prompt/tools |
| `approval` approval_rejected | supervisor rejected | expected; not an incident |

## Alerts
* **grounded-rate-low**: compare retrieval eval (`EVAL_EMBEDDER=configured python -m evals.run_retrieval`) and nightly agent eval; check last corpus/index, prompt, model or config change (`config_version`, `prompt_version` are in every report). Roll back via deploy workflow (circuit breaker rolls back failed deploys automatically).
* **latency-p95**: dashboard: LLM vs tool vs retrieval spans; `avg_steps` rising ⇒ looping.
* **cost-per-hour**: `/v1/monitoring/status` → tokens/avg cost; look for a user/loop; adjust `limits.user_daily_cost_usd`.
* **error-rate**: failure_stages breakdown in `/v1/monitoring/status`.
* `pricing_unconfigured` info alert: fill `llm.pricing_usd_per_mtok`; until then cost figures are meaningless.

## Accuracy review (humans are part of the loop)
Weekly: sample ~20 completed runs (`GET /v1/runs/{id}`), read answer vs cited clauses, record misses as new cases in
`evals/golden.jsonl`. Review all 👎 feedback. The verifier proves citations/numbers exist, not that they are *the right ones*.

## Approvals
Supervisors use the *Approvals* tab or `GET /v1/approvals/pending` → `POST /v1/approvals/{run_id}/decision`. Requester ≠ approver. Every request/decision/execution is in the `audit` table. Pending approvals live only in the single task's SQLite, if the task restarts they are lost; users re-ask.

## Routine
* Keys: `python scripts/create_api_key.py <user> <role>`; store only the digest in Secrets Manager; rotate on exposure (rotate first, then clean history).
* Retention: schedule `python scripts/purge_retention.py` daily.
* New corpus: replace files in `data/corpus`, `python -m insurance_agent.rag.ingest`, run both evals, ship via PR.


## Streamlit front end (caseworker chat + supervisor approvals)
```bash
source .venv/bin/activate
python -m insurance_agent.mock_claims                    # terminal 1 (port 9000)
python serve.py                                           # terminal 2 (port 8080, backend must be up first)
BACKEND_URL=http://localhost:8080 streamlit run frontend/streamlit_app.py   # terminal 3 -> http://localhost:8501
```
With auth enabled, paste an API key in the sidebar and press **Sign in**: the UI shows who you are and shows your own
conversation (each user keeps theirs while the tab stays open). Use **Switch user** to sign in with another key (caseworker key to ask, supervisor key for the Approvals
tab). With `AUTH_DISABLED=true` (local only) press Sign in with the field empty. Streamlit is a dev dependency (`requirements-dev.txt`).
