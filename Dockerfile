# syntax=docker/dockerfile:1
FROM python:3.11-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
# CPU-only torch keeps the image ~1.5 GB smaller than the default CUDA wheel.
RUN pip install --prefix=/install torch --index-url https://download.pytorch.org/whl/cpu
COPY requirements.txt .
RUN pip install --prefix=/install -r requirements.txt

FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=8080 HF_HOME=/opt/hf \
    DATABASE_PATH=/var/lib/agent/agent.db ENVIRONMENT=production
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
 && mkdir -p /var/lib/agent /opt/hf && chown app /var/lib/agent
COPY --from=builder /install /usr/local
WORKDIR /app
COPY insurance_agent ./insurance_agent
COPY configs ./configs
COPY data ./data
COPY static ./static
COPY serve.py ./
# Bake the embedding model and the vector index into the image so the container runs with a read-only root
# filesystem, needs no outbound access to Hugging Face at start-up, and starts fast.
RUN python -m insurance_agent.rag.ingest && chown -R app /app/data/index /opt/hf
USER 10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://localhost:{os.environ[\"PORT\"]}/health')"
CMD ["sh", "-c", "uvicorn serve:app --host 0.0.0.0 --port ${PORT} --workers 1 --proxy-headers"]
