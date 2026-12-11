# syntax=docker/dockerfile:1

# --- assets: Tailwind CSS (scans the templates) and htmx, no Node in the final image ---
FROM node:24-alpine AS assets
WORKDIR /build
COPY package.json ./
RUN npm install --no-audit --no-fund --loglevel=error
COPY src/ksef_hub/web ./src/ksef_hub/web
RUN npm run build

# --- build: install the package and its dependencies into a virtualenv ---
FROM python:3.13-slim AS build
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /build
# Dependencies first, so a code change does not reinstall them (layer cache).
COPY pyproject.toml README.md ./
RUN mkdir -p src/ksef_hub && touch src/ksef_hub/__init__.py && pip install . && pip uninstall -y ksef-hub
COPY src ./src
COPY --from=assets /build/src/ksef_hub/web/static/app.css /build/src/ksef_hub/web/static/htmx.min.js ./src/ksef_hub/web/static/
RUN pip install --no-deps .

# --- runtime: virtualenv, Tesseract OCR (Polish + English), migrations ---
FROM python:3.13-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    # Behind the Ingress, Helm sets the proxy addresses; uvicorn then trusts X-Forwarded-*.
    FORWARDED_ALLOW_IPS=127.0.0.1
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-pol tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*
# Fixed numeric UID/GID: Kubernetes `runAsNonRoot` can verify it without /etc/passwd.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app
WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY alembic.ini ./
COPY migrations ./migrations
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["uvicorn", "ksef_hub.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
