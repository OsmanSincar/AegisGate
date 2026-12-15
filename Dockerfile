FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

RUN pip install --no-cache-dir uv==0.13.15 && \
    addgroup --system aegis && \
    adduser --system --ingroup aegis aegis

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app ./app
COPY infra ./infra
RUN uv sync --frozen --no-dev && mkdir -p /app/models && chown -R aegis:aegis /app

ENV PATH="/app/.venv/bin:${PATH}"

USER aegis
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
