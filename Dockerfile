FROM python:3.12-slim
ARG DEBIAN_MIRROR=https://deb.debian.org
RUN sed -i "s|http://deb.debian.org|$DEBIAN_MIRROR|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
       build-essential git curl ca-certificates ripgrep unzip poppler-utils \
    && rm -r /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.11.17 /uv /uvx /usr/local/bin/
ENV HOME=/env PATH=/env/.local/bin:/env/.venv/bin:$PATH UV_PROJECT_ENVIRONMENT=/env/.venv
WORKDIR /work
