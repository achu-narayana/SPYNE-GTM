# One image for the whole platform: the React frontend is built, then served by the Python
# backend (API + static files) on port 7860. Used by Hugging Face Spaces (Docker SDK).
#   docker build -t spyne-gtm .
#   docker run -p 7860:7860 -e GTM_APP_PASSWORD=change-me spyne-gtm

# ---- 1. frontend --------------------------------------------------------------------
FROM node:22-bookworm-slim AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- 2. backend ---------------------------------------------------------------------
FROM python:3.13-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    CRAWL4AI_NO_CLOUD_NOTICE=1 \
    GTM_LOG_LEVEL=WARNING \
    HOME=/home/user

# Hugging Face runs containers as user 1000.
RUN useradd --create-home --uid 1000 user
WORKDIR /home/user/app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install ".[agents,api]" \
    && playwright install --with-deps chromium \
    && chown -R user:user /ms-playwright

COPY --chown=user:user config ./config
COPY --chown=user:user data_synthetic ./data_synthetic
COPY --chown=user:user evals ./evals
COPY --chown=user:user scripts ./scripts
COPY --chown=user:user deploy/huggingface/start.sh ./start.sh
COPY --chown=user:user --from=frontend /build/dist ./frontend/dist
RUN mkdir -p data && chown -R user:user /home/user/app

USER user
RUN crawl4ai-setup || true

EXPOSE 7860
CMD ["sh", "./start.sh"]
