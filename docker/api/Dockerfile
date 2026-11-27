# FinSight API and worker image (CPU). Build from the repo root:
#   docker build -f docker/api/Dockerfile -t finsight-api --build-arg CODE_VERSION=$(git rev-parse --short HEAD) .
# Roughly 1 GB of wheels download on the first build (torch CPU is most of it).
FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

# CPU-only torch from the PyTorch index (the PyPI Linux wheel pulls ~3 GB of CUDA libraries).
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch==2.15.0
COPY backend/requirements.lock backend/requirements.lock
# The lock is pinned and complete, so install it without resolving (torch is already the CPU build).
RUN pip install --no-deps -r backend/requirements.lock

COPY backend backend
# Editable install keeps the code at /app/backend/src, so REPO_ROOT (alembic.ini, data/, models/) is /app.
RUN pip install --no-deps -e ./backend \
 && useradd --create-home --uid 10001 finsight \
 && mkdir -p /app/data /app/models \
 && chown -R finsight:finsight /app/data /app/models
COPY docker/api/entrypoint.sh /usr/local/bin/finsight-entrypoint
RUN chmod 0755 /usr/local/bin/finsight-entrypoint

ARG CODE_VERSION=unknown
ENV FINSIGHT_CODE_VERSION=${CODE_VERSION} FINSIGHT_AUTH=required FINSIGHT_API_DOCS=false
USER finsight
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=30s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=2).status==200 else 1)"
ENTRYPOINT ["finsight-entrypoint"]
CMD ["api"]
