FROM docker:29-cli AS docker
FROM ghcr.io/astral-sh/uv:0.11.29 AS uv
FROM python:3.13-slim
COPY --from=docker /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker /usr/local/libexec/docker/cli-plugins /usr/local/libexec/docker/cli-plugins
COPY --from=uv /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates jq && rm -rf /var/lib/apt/lists/*
ARG ABX_PLUGINS_REF=71991e688cd0342e092039f78099fcfb88541205
RUN uv pip install --system "abx-plugins @ git+https://github.com/ArchiveBox/abx-plugins.git@${ABX_PLUGINS_REF}"
COPY . /app
RUN uv pip install --system /app
ENV PYTHONUNBUFFERED=1
CMD ["archivebox-hub", "start"]
