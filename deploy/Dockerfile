FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

RUN apt-get update && apt-get install -y --no-install-recommends tzdata ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev

COPY main.py ./
COPY src ./src

RUN useradd --create-home --uid 10001 runner \
    && mkdir -p /app/.data/logs /app/.data/browser-profile \
    && chown -R runner:runner /app

USER runner

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import json, time; from datetime import datetime, timezone; from pathlib import Path; p=Path('/app/.data/status.json'); d=json.loads(p.read_text()); age=(datetime.now(timezone.utc)-datetime.fromisoformat(d['updated_at'])).total_seconds(); assert age < 180 or d['state'] in ('waiting_session',)"

CMD ["uv", "run", "--no-sync", "main.py", "run", "--schedule", "window_24h_5min", "--watch-session"]
