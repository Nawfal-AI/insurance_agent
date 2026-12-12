# Partner Brief: Swiss Cantonal Insurance Office (KVG/LAMal Q&A Assistant)

**Project reference:** SDSC-INS-2026-001  
**Partner type:** Public sector, cantonal administration  
**Domain:** Swiss public health insurance (KVG / LAMal)  
**Status:** Prototype → Production


## Partner context

A Swiss cantonal insurance office handles thousands of policyholder enquiries
per year about coverage, deductibles, claim processes, and disputes under the
Swiss Federal Health Insurance Act (KVG / LAMal). Currently, caseworkers look
up answers manually in long policy PDFs, leading to inconsistent answers and
high handling time.

The office wanted a tool that would let any caseworker, regardless of
technical background: query policy documents in plain language (German,
French, or English) and receive a grounded, citable answer within seconds.


## Problem definition (from stakeholder workshops)

| Pain point | Impact |
|-|-|
| Caseworkers spend 5 to 10 min per query on manual PDF search | High handling time, inconsistent answers |
| New staff take weeks to learn policy document structure | Slow onboarding |
| Answers not always cited to source clause | Auditability risk under FINMA/BAG oversight |


## Production requirements (defined jointly with partner)

| Requirement | Target |
|-|-|
| Response latency | < 2 000 ms (p95) |
| Uptime | 99 % monthly |
| Answer grounding | Every factual claim must cite a policy section |
| Data residency | EU / Switzerland (AWS eu-central-1 Frankfurt) |
| GDPR compliance | No PII stored; query logs anonymised after 30 days |
| Languages | German, French, English |
| Audience | Non-technical caseworkers, no ML knowledge assumed |


## Solution architecture

```
Caseworker (browser / Streamlit UI)
        │
        ▼
  FastAPI (AWS ECS Fargate, eu-central-1)
        │
        ├── FAISS vector store (policy clause embeddings, built at startup)
        │        └── sentence-transformers/all-MiniLM-L6-v2
        │
        ├── LangGraph ReAct agent
        │        ├── search_policy_documents (RAG retrieval)
        │        ├── calculate (arithmetic for claim amounts)
        │        └── lookup_term (insurance glossary)
        │
        └── LLM (Claude via Anthropic API — eu-data-residency endpoint)

Logging → AWS CloudWatch Logs (structured JSON, 30-day retention)
Secrets → AWS Secrets Manager (API keys — never in code or env files)
CI/CD   → GitHub Actions → ECR → ECS rolling deploy
```


## Industrialization decisions

**Implemented in v2 (see docs/REQUIREMENTS_MAP.md for file-level evidence):**
- API-key authentication with roles (caseworker / supervisor / admin); only hashed keys are stored
- Least-privilege tools per role; write actions (`escalate_claim`) require a *different* supervisor's approval (four-eyes)
- Every run is traced span-by-span; failures carry a stage and a root-cause span
- Grounding verifier: citations must reference clauses retrieved in the same run, and every number must be traceable
  to a clause, tool result or the user's message; one repair attempt, otherwise a safe fallback message
- Monitoring of response time, cost and accuracy proxies (grounded rate, user feedback) with SLO alerts
- Text retention: question/answer text purged after 30 days by `scripts/purge_retention.py` (schedule it); PII patterns
  (AHV number, IBAN, e-mail, phone, card) are redacted before logging/persisting
- Hardened container (non-root, read-only root filesystem), OIDC-based CI/CD with a manual approval gate

**Still open / needs a decision by the partner (not claimed as done):**
- SSO integration (API keys are an interim mechanism)
- Data residency: the LLM provider's regional endpoint and data-processing terms must be confirmed contractually;
  the code does not enforce it
- Multi-task deployment needs a shared database instead of SQLite (see README "Known limits")
- Real policy documents, a human-labelled evaluation set, and a calibrated latency target (the 2 s p95 in the original
  brief is unrealistic for a multi-step tool-using agent on a hosted model; the default SLO is 6 s until measured)

## Non-technical summary (for partner stakeholders)

> The assistant works like a knowledgeable colleague who has read every page
> of the KVG/LAMal policy documents. You type your question in plain language;
> it searches the documents, finds the relevant clauses, and gives you a cited
> answer in seconds. It never guesses, if the answer isn't in the documents,
> it says so.
