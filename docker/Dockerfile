# Build from the project root:
#   docker build -f docker/Dockerfile -t spyne-gtm .
#   docker build -f docker/Dockerfile --build-arg WITH_AGENT_REACH=true -t spyne-gtm .
FROM python:3.13-slim-bookworm

ARG WITH_AGENT_REACH=false
# Agent Reach comes from its GitHub releases only. The PyPI "agent-reach" is unrelated.
ARG AGENT_REACH_URL=https://github.com/Panniantong/Agent-Reach/releases/latest/download/agent-reach.zip

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    GTM_CONFIG_DIR=/app/config \
    CRAWL4AI_NO_CLOUD_NOTICE=1

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install . \
    && playwright install --with-deps chromium \
    && useradd --create-home --uid 10001 gtm

# Optional: platform collection. Only the public routes work in a container;
# no browser and no login is set up here.
RUN if [ "$WITH_AGENT_REACH" = "true" ]; then \
        pip install uv \
        && UV_TOOL_DIR=/opt/uv-tools UV_TOOL_BIN_DIR=/usr/local/bin uv tool install "$AGENT_REACH_URL"; \
    fi

COPY config ./config
RUN mkdir -p /app/data /app/out && chown -R gtm:gtm /app/data /app/out /ms-playwright
USER gtm

# Run as the final user so that Crawl4AI's files land in its home directory.
RUN crawl4ai-setup

ENTRYPOINT ["gtm"]
CMD ["--help"]
