# syntax=docker/dockerfile:1
# Market scraper service: runs the Cardmarket scrapers on behalf of the
# mtg-builder backend so the whole stack can run in Docker.  It detects no
# browser itself — in Docker it attaches to a Chrome started on the host with
# remote debugging enabled (MARKET_CDP_URL, default host.docker.internal:9222).
FROM python:3.13-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

COPY requirements.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install -r requirements.txt

COPY . .

ENV PYTHONPATH=/app \
    MARKET_DIR=/app/var/output/market

EXPOSE 9099

CMD ["python", "scripts/market_service.py", "--host", "0.0.0.0", "--port", "9099"]
