## What & why

## Checklist
- [ ] Tests added/updated (`pytest`); no test passes on HTTP 500 / skipped silently
- [ ] If retrieval, prompts, tools or models changed: `python -m evals.run_retrieval` (and `evals.run_agent` if a key is available) results pasted below
- [ ] New tool? Declared role permissions, `requires_approval` for writes, args schema, timeout, tests
- [ ] No secrets, real customer data or PII in code, fixtures or logs
- [ ] Docs / RUNBOOK updated if behaviour or alerts changed

## Eval results
