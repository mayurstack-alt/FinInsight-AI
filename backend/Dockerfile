# Stage 1: build runtime virtual environment with pinned dependencies only.
FROM python:3.14-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --upgrade "pip>=25" \
    && pip install --no-cache-dir -r /tmp/requirements.txt

# Stage 2: lean runtime image (no pip cache, dev tools, or deferred RAG packages).
FROM python:3.14-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OMP_THREAD_LIMIT=1 \
    PATH="/opt/venv/bin:$PATH"

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd -r appgroup && useradd -r -g appgroup -m -d /home/appuser appuser

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY app ./app
COPY alembic.ini ./alembic.ini
COPY migrations ./migrations

RUN chown -R appuser:appgroup /app
USER appuser

EXPOSE 8000

# Service-specific healthchecks live in docker-compose.yml / orchestrator manifests
# so the Celery worker does not inherit an HTTP port 8000 probe.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
