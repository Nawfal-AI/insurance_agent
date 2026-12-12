# Handover: Insurance Agent v2

Audience: the person who owns and extends this repo. Read this first, then `README.md`.


## 1. Status in one paragraph

A FastAPI service with a bounded agent loop (retrieval + 6 tools + verifier), role-based permissions, approval-gated
write actions, per-run tracing, and cost/latency/accuracy monitoring. **75 offline tests pass** (scripted LLM, local mock
HTTP APIs, deterministic embedder). **Never run by the author:** the FastAPI layer (tests written, not executed), real LLM
providers, the sentence-transformers model, Docker build, `ruff`, AWS deployment, the public FX API. Treat those as "likely
works, must be verified": see §7.


## 2. API keys and secrets, what exists and where it goes

**Rule: never put a key in any file that is committed to git.** Keys live in a local `.env` (git-ignored), in your shell
environment, in GitHub secrets, or in AWS Secrets Manager. You do not edit Python/YAML source to add a key.

| Secret | Needed for | Required? | How to get it | Where to put it |
|-|-|-|-|-|
| **LLM provider key**: `GROQ_API_KEY` *or* `ANTHROPIC_API_KEY` *or* `OPENAI_API_KEY` *or* `GOOGLE_API_KEY` (Ollama needs none) | Real answers | Only if `LLM_PROVIDER` ≠ `demo`. **One** provider is enough. | Provider's console | Local: `.env`. CI nightly eval: GitHub secret of the same name. AWS: Secrets Manager → `secrets` in `infra/aws/ecs_task_definition.json` |
| `LLM_PROVIDER` (+ optional `LLM_FALLBACK_PROVIDER`) | Chooses the provider | Yes (default in `.env.example` is `demo`, no key) |, | `.env` |
| **App API keys** (`AUTH_KEYS_JSON` or `AUTH_KEYS_FILE`) | Callers of *this* service (roles caseworker / supervisor / admin) | Yes, unless `AUTH_DISABLED=true` (dev only; refused when `ENVIRONMENT=production`) | **You generate them:** `python scripts/create_api_key.py alice caseworker` → prints the key (give to user) and a hashed JSON entry | Hashed JSON → `.env` as `AUTH_KEYS_JSON='{...}'` / Secrets Manager. The plain key goes only to the user (sent as header `X-API-Key`) |
| `CLAIMS_API_TOKEN` | Bearer token for the claims system | Yes for tools; any string for the mock | Real claims system admin; for local mock choose any value | `.env`, **same value** for the mock server and the API |
| `CLAIMS_API_BASE_URL` | URL of the claims system | Yes (default `http://localhost:9000`) |, | `.env` |
| `METRICS_TOKEN` | Lets a Prometheus scraper read `/metrics` | Optional | Generate any long random string | `.env` / Secrets Manager |
| `SMOKE_TEST_API_KEY` | Post-deploy smoke test in GitHub Actions | Only for CD | Create a caseworker key | GitHub → Settings → Secrets → Actions |
| `DEV_API_KEY` | Pre-fills the Streamlit sidebar | Optional | A caseworker key | Your shell |

The frankfurter.dev FX API needs **no key**.

### Files you touch for keys (exhaustive)
1. **`.env`**: create with `cp .env.example .env`, then fill in. This is the only file you normally edit.
   (`serve.py`, the mock claims server and `evals/run_agent.py` load it automatically; Docker Compose reads it via `env_file`.)
2. **`.env.example`**: template only. Leave placeholders; never write a real key here.
3. **GitHub → repo Settings**, secrets: `GROQ_API_KEY`/`ANTHROPIC_API_KEY`, `SMOKE_TEST_API_KEY`; variables: `EVAL_LLM_PROVIDER`, `AWS_REGION`, `ECR_REPOSITORY`, `ECS_CLUSTER`, `ECS_SERVICE`, `AWS_DEPLOY_ROLE_ARN`, `PUBLIC_BASE_URL`.
4. **AWS Secrets Manager**: create the secrets, then replace `YOUR_ACCOUNT_ID` in the ARNs inside `infra/aws/ecs_task_definition.json` (ARNs, not keys).

Nothing else. In particular **do not** edit `configs/agent.yaml`, `insurance_agent/*.py`, or the Dockerfile with keys.

If a key ever lands in git: **rotate it first**, then clean history (see `NOTES.md` §4).


## 3. What you must learn, ordered topic map

Order = the order in which you need them to understand and defend this project. "Where" points to the code.

### A. Foundations
| Topic | Subtopics / concepts | Where |
|-|-|-|
| Python 3.11 | dataclasses, type hints, `contextvars`, context managers, `concurrent.futures`, `ast`, `decimal`, threading locks | everywhere |
| HTTP & REST | methods, status codes (401/403/404/409/429/5xx), headers, idempotency, timeouts, JSON | `tools/http_client.py`, `mock_claims/server.py` |
| SQL / SQLite | schema, indexes, upsert, WAL, atomic compare-and-set | `store.py` |
| Linux, shell, env vars | `.env`, exporting variables, processes, ports | README |

### B. LLM agents (core of the job description)
| Topic | Subtopics / concepts | Where |
|-|-|-|
| LLM basics | tokens, context window, temperature, system vs user messages, usage/cost, latency | `llm/`, `llm/pricing.py` |
| **Tool / function calling** | JSON-schema tool definitions, model emits `tool_calls`, you execute and return `tool` messages, argument validation, errors as observations | `tools/base.py`, `tools/builtin.py`, `agent/runner.py` |
| **Agent loop** | ReAct-style loop, stop conditions, max steps, token budgets, retries/backoff, provider fallback, multi-tool turns | `agent/runner.py` |
| **Prompt & context engineering** | system prompt design, versioning, grounding rules, history truncation, output caps, repair prompts, canary token, prompt-injection (direct and via retrieved data) | `agent/prompts.py`, `security/guardrails.py` |
| Human-in-the-loop | pause/resume state, approval queue, four-eyes principle, audit trail | `runner._process_pending_queue`, `service.decide_approval` |
| Adapters | LangChain chat models as a thin provider layer | `llm/langchain_adapter.py` |

### C. RAG and data
| Topic | Subtopics / concepts | Where |
|-|-|-|
| **Unstructured data processing** | loading md/txt/pdf, chunking with overlap, metadata, citation keys | `rag/chunking.py` |
| **Embeddings & vector search** | dense embeddings, cosine similarity on normalised vectors, multilingual models, exact vs approximate search (numpy vs FAISS) | `rag/embeddings.py`, `rag/index.py` |
| **Hybrid retrieval** | BM25 (TF-IDF family), Reciprocal Rank Fusion, score thresholds, "no result" handling, optional reranking | `rag/bm25.py`, `rag/retriever.py` |
| Index lifecycle | fingerprinting, persisting, rebuild on change | `rag/retriever.build`, `rag/ingest.py` |
| **Structured data processing** | schema validation, typed parsing, row-level data-quality report | `structured.py`, `data/structured/` |

### D. Evaluation and testing
| Topic | Subtopics / concepts | Where |
|-|-|-|
| Retrieval metrics | hit@k, MRR, abstention rate | `evals/run_retrieval.py` |
| Agent evaluation | golden dataset, deterministic checks (tool choice, citation, numbers, abstention, injection, approval gate), latency/cost, quality gates | `evals/run_agent.py`, `evals/golden.jsonl`, `configs/eval_thresholds.yaml` |
| Grounding verification | citation validity, numeric traceability, limits of automatic checks | `agent/verifier.py` |
| Testing | unit vs integration, test doubles (scripted LLM, local HTTP server), fault injection, avoiding vacuous tests | `tests/` |
| MLflow (optional) | logging params/metrics/artifacts | `evals/log_to_mlflow.py` |

### E. Security and governance
| Topic | Subtopics / concepts | Where |
|-|-|-|
| Authentication | API keys, hashing (SHA-256), fail-closed config | `security/auth.py` |
| Authorization | RBAC, least privilege (role-filtered tools), ownership checks | `security/auth.py`, `service.py` |
| Abuse controls | rate limiting (token bucket), cost caps, input limits | `RateLimiter`, `service.ask` |
| Data protection | PII detection/redaction (AHV, IBAN…), retention purge, data minimisation, GDPR/revDSG basics | `security/pii.py`, `store.purge_text_older_than` |
| Web/LLM security | SSRF (host allow-list), injection, safe arithmetic (no `eval`), error-message leakage, CORS | `http_client.py`, `tools/builtin.py`, `api/app.py` |

### F. Observability and reliability
| Topic | Subtopics / concepts | Where |
|-|-|-|
| **Tracing** | traces/spans, parent-child, failure stages, root-cause selection | `observability/tracing.py` |
| Metrics | counters, histograms, percentiles (p50/p95/p99), Prometheus text format | `observability/metrics.py`, `monitoring.py` |
| Logging | structured JSON logs, correlation ids, CloudWatch Embedded Metric Format | `observability/logging.py` |
| SLOs & alerting | latency/error/accuracy/cost SLOs, alarms, dashboards | `configs/agent.yaml` (`slo`), `infra/aws/` |
| Resilience patterns | timeouts, bounded retries with jittered backoff, circuit breaker, idempotency keys, graceful degradation | `tools/http_client.py` |

### G. Engineering workflow and cloud
| Topic | Subtopics / concepts | Where |
|-|-|-|
| **Git workflow** | trunk-based dev, short branches, conventional commits, PRs, CODEOWNERS, branch protection | `CONTRIBUTING.md`, `.github/` |
| CI/CD | GitHub Actions, test matrix, quality gates, vulnerability scanning, OIDC to AWS, manual approval environments, rollbacks | `.github/workflows/` |
| **Docker / sandboxing** | multi-stage builds, non-root user, read-only filesystem, dropped capabilities, health checks | `Dockerfile`, `docker-compose.yml` |
| **AWS** | ECS Fargate, ECR, ALB health checks, Secrets Manager, IAM roles, CloudWatch Logs/Metrics/Alarms, deployment circuit breaker | `infra/aws/`, `DEPLOYMENT.md` |
| API design | FastAPI, Pydantic models, dependency injection, middleware, error mapping, versioned routes | `api/app.py`, `service.py` |

### Suggested learning order (about 3 weeks part-time)
1. Run everything locally with `demo` (README) and read `tests/test_agent_loop.py`, it documents behaviour better than prose.
2. Tool calling + agent loop (`runner.py`) → 3. verifier + prompts → 4. RAG (`rag/`) → 5. evals → 6. auth/approvals/service → 7. tracing/monitoring → 8. Docker/CI/AWS.


## 4. Repository map

```
insurance_agent/        application package
  api/app.py            HTTP layer only (auth, models, error mapping)
  service.py            business rules: RBAC, limits, approvals, feedback, monitoring entrypoints
  agent/                runner (loop), verifier, prompts
  llm/                  provider adapter, scripted/demo LLMs, pricing
  tools/                registry+validation, built-in tools, resilient HTTP client
  rag/                  chunking, embeddings, BM25, index, hybrid retriever, ingest CLI
  security/             auth, guardrails, PII
  observability/        tracing, metrics, JSON logs + EMF
  store.py monitoring.py structured.py config.py mock_claims/
configs/                agent.yaml (behaviour), eval_thresholds.yaml (quality gates)
data/                   corpus/ (synthetic policy clauses), structured/ (claims.csv, glossary.json)
evals/                  golden.jsonl, retrieval eval, agent eval, MLflow logger
tests/                  75+ tests (+ test_api.py needing FastAPI)
infra/aws/              task definition, service, dashboard, alarms
.github/                CI, deploy, nightly eval, templates
docs/                   REQUIREMENTS_MAP.md, RUNBOOK.md, screenshots/
```


## 5. How to run (short form; details in README)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env                          # demo mode, no key needed
pytest
python -m insurance_agent.mock_claims --port 9000      # terminal 1
EMBEDDER_KIND=hashing uvicorn serve:app --port 8080    # terminal 2 -> http://localhost:8080
```
Real model: edit `.env` → `LLM_PROVIDER=groq`, `GROQ_API_KEY=...`, remove `EMBEDDER_KIND=hashing`.


## 6. Decisions you should be able to explain

- Custom agent loop instead of a framework agent: needed pause/resume for approvals, step/token budgets, typed failure stages, and a verification gate.
- Verification is code, not prompt: `NOTES.md` shows prompt-only rules just moved the failure around.
- Hybrid retrieval: keyword search catches ids/exact terms, embeddings catch paraphrase; RRF merges ranks without tuning scales.
- Least privilege twice: the model is only shown permitted tools, and the server re-checks every call.
- SQLite + one task now: simplest durable state for approvals; swap `store.py` for Postgres to scale out.
- Honest evaluation: retrieval thresholds could not separate unanswerable questions with the lexical embedder, so I did not pretend they could.


## 7. Open items (do these before calling it production)

- [ ] `pip install -r requirements-dev.txt && pytest`, fix anything in `tests/test_api.py` (never executed by the author).
- [ ] `ruff check .`, lint is set to a minimal rule set; widen it once clean.
- [ ] Run `EVAL_EMBEDDER=configured python -m evals.run_retrieval` (real multilingual model); record results in README.
- [ ] Run `EVAL_SKIP_NETWORK=1 python -m evals.run_agent` with a real key; set `configs/eval_thresholds.yaml` `agent:` values from the observed numbers; record in README.
- [ ] Fill model prices in `configs/agent.yaml` (`llm.pricing_usd_per_mtok`), otherwise cost = "unpriced".
- [ ] Decide the real p95 latency SLO after measuring (default 6000 ms).
- [ ] `docker build .` and run the container read-only (CI job `docker` does this).
- [ ] Test `convert_currency` against the live frankfurter.dev API (v1 path is the deprecated-but-working one; v2 exists).
- [ ] Replace the synthetic corpus with real, anonymised documents; extend `evals/golden.jsonl` with real questions; have a human label a sample.
- [ ] Add a fresh chat screenshot to `docs/screenshots/` and reference it in the README.
- [ ] Create your own Git history and PRs (see `CONTRIBUTING.md`); enable branch protection.
- [ ] Validate `infra/aws/*` in a sandbox AWS account; set GitHub variables/secrets (§2).
- [ ] Multi-task scaling or SSO → Postgres store / SSO (documented limits in README).
- [ ] Confirm the LLM provider's data-residency and data-processing terms contractually.


## 8. Known limitations (also in README)

SQLite single-task store; automatic verifier cannot judge semantic faithfulness; pattern-based PII redaction only; per-process
rate limiter; thread-based tool timeouts cannot kill a hung thread; API keys are interim to SSO; synthetic data.


## 9. Troubleshooting

| Symptom | Likely cause | Fix |
|-|-|-|
| `RuntimeError: No API keys configured` at startup | Neither `AUTH_KEYS_JSON` nor `AUTH_DISABLED=true` set | Set one in `.env` |
| `AUTH_DISABLED is not allowed when ENVIRONMENT=production` | Expected safety check | Use real keys |
| `RuntimeError: GROQ_API_KEY is not set …` | Provider chosen but key missing | Set the key or `LLM_PROVIDER=demo` |
| 401 on every call | Missing/incorrect `X-API-Key` header | Send the **plain** key, not the hash |
| `claims` tool returns `ERROR[upstream_error]` / 401 | Mock not running, or token mismatch | Start the mock; same `CLAIMS_API_TOKEN` on both sides |
| First start is very slow | Downloading the embedding model | Wait once, or `EMBEDDER_KIND=hashing` for dev |
| Answers are the fallback message | Verifier rejected the answer | Open `GET /v1/traces/{trace_id}` → `verify` span `issues` |
| Pending approval vanished after restart | Runtime state is local SQLite | Known limit; ask again |
