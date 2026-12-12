# Capability to implementation to evidence

Status legend: ✅ implemented and covered by tests that ran offline · 🟡 implemented, not exercised live · ⛔ not done

| # | Capability | Where | Evidence | Status |
|-|-|-|-|-|
| 1 | **Tool / function calling against real APIs** | `tools/builtin.py` (6 tools), `tools/http_client.py`, `tools/base.py`, `mock_claims/` | `test_http_client.py` (retries, breaker, allow-list/SSRF, idempotency, auth), `test_calculator_and_tools.py`; claims API is a real HTTP service (mock in dev), FX tool targets the public Frankfurter/ECB API | ✅ HTTP contract · 🟡 live FX call |
| 2 | **RAG with vector search** | `rag/` (chunking, embeddings, `index.py` numpy/FAISS, BM25, hybrid RRF retriever, persisted index) | `test_retrieval_and_data.py`; `evals/run_retrieval.py` hit@3 0.957 (lexical baseline) | ✅ numpy+hashing · 🟡 sentence-transformers, FAISS |
| 3 | **Prompt & context engineering** | `agent/prompts.py` (versioned, canary), history truncation, tool-output caps, untrusted-content sanitising, repair prompt | `test_agent_loop.py` (repair, injection, leak) | ✅ |
| 4 | **Agent evaluation & testing** | `tests/` (100+ tests incl. scripted-LLM loop tests), `evals/golden.jsonl` (31 cases, 8 categories), `run_retrieval.py` (CI gate), `run_agent.py` (live LLM, gated), nightly workflow | Retrieval gate passes; harness validated against scripted + demo LLM | ✅ harness · 🟡 live-model scores not yet measured |
| 5 | **Structured & unstructured data processing** | `structured.py` (validated CSV → rows + error report), `rag/chunking.py` (md/txt/pdf), glossary JSON | `test_retrieval_and_data.py` (dirty-CSV, chunking, dup ids) | ✅ · 🟡 PDF path |
| 6 | **Git workflow and cloud environment** | `CONTRIBUTING.md`, `.github/` (CI, OIDC deploy w/ approval gate, nightly eval, CODEOWNERS, dependabot, PR template), pre-commit, devcontainer, hardened Docker (non-root, read-only), AWS ECS/CloudWatch IaC; tools run with allow-listed hosts + timeouts | CI runs on GitHub Actions; the Docker image build and the AWS deployment have not been executed against a live account | 🟡 |
| 7a | **Traces failures to their source** | `observability/tracing.py` (span tree, failure stages, `root_cause`), `GET /v1/traces/{id}`, `scripts/trace_view.py`, `run_failure` log events, CloudWatch queries | `test_security_and_observability.py`, `test_agent_loop.py` (root cause = `http.request` / `llm.call` / `verify`) | ✅ |
| 7b | **Permissions** | `security/auth.py` (hashed keys, roles), role-filtered tools, `service._require`, audit table, run ownership | `test_agent_loop.py` (RBAC, four-eyes, permission denied), `test_service_and_monitoring.py` | ✅ |
| 7c | **Approval steps** | `runner._process_pending_queue/_apply_resume`, `/v1/approvals/*`, atomic claim-pending, audit | approve / reject / self-approve / double-approve tests | ✅ |
| 7d | **Monitor accuracy, cost, response time** | `monitoring.py`, `/v1/monitoring/status`, `/metrics`, EMF → CloudWatch dashboard + alarms, grounded-rate + feedback as live accuracy proxies, nightly eval | `test_service_and_monitoring.py` (alerts on latency/grounding/cost/feedback) | ✅ logic · 🟡 CloudWatch wiring · prices must be configured |
