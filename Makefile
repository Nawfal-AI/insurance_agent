.PHONY: install test lint eval-retrieval eval-agent run mock ingest
install: ; pip install -r requirements-dev.txt
test: ; pytest
lint: ; ruff check .
eval-retrieval: ; EMBEDDER_KIND=hashing python -m evals.run_retrieval
eval-agent: ; python -m evals.run_agent --skip-network
ingest: ; python -m insurance_agent.rag.ingest
mock: ; python -m insurance_agent.mock_claims --port 9000
run: ; uvicorn serve:app --reload --port 8080
