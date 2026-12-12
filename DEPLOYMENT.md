# Deployment

## Local
```bash
pip install -r requirements-dev.txt
cp .env.example .env
EMBEDDER_KIND=hashing python -m insurance_agent.mock_claims --port 9000 &
EMBEDDER_KIND=hashing python serve.py        # http://localhost:8080  (health: /health, readiness: /ready)
```
Docker: `docker compose build`, then `docker compose up` (API and mock claims). Streamlit runs on the host: `streamlit run frontend/streamlit_app.py`.
The image bakes the embedding model + index, runs as UID 10001, and works with a read-only root filesystem (writable: `/var/lib/agent`, `/tmp`).

## AWS (ECS Fargate, eu-central-1)
1. **Secrets Manager**: `insurance-agent/auth-keys` (JSON from `scripts/create_api_key.py`, digests only), LLM key, `claims-api-token`, `metrics-token`.
2. **IAM**: GitHub OIDC role (`AWS_DEPLOY_ROLE_ARN`) allowed to push to ECR and update the service; task execution role may read the secrets above.
3. **Service**: fill placeholders in `infra/aws/ecs_service.json` and create it. Keep `desiredCount: 1` (SQLite store). ALB health check → `/ready`.
4. **Observability**: create log group `/ecs/insurance-agent` (30-day retention), import `infra/aws/cloudwatch_dashboard.json`, deploy `infra/aws/cloudwatch_alarms.yaml` with your SNS topic.
5. **GitHub**: environment `production` with required reviewers; repo variables `AWS_REGION ECR_REPOSITORY ECS_CLUSTER ECS_SERVICE AWS_DEPLOY_ROLE_ARN PUBLIC_BASE_URL`; secret `SMOKE_TEST_API_KEY`.
6. Merge to `main` → CI → (approval) → build/push → deploy → wait for stability (auto-rollback on failure) → `scripts/smoke_test.sh`.
7. Schedule `python scripts/purge_retention.py` daily (ECS scheduled task).

Before go-live: fill `llm.pricing_usd_per_mtok`, run `python -m evals.run_agent` against the production model and set
`configs/eval_thresholds.yaml` from the observed numbers, and confirm the LLM provider's data-residency terms.
**None of the AWS pieces were executed while building this repo, validate them in a sandbox account first.**
