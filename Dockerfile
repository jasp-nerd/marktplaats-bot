# Build stage: resolve and install dependencies into a self-contained virtualenv.
# Both base images are pinned by digest so a rebuild of the same commit gets the same bytes;
# Dependabot moves the digests forward weekly.
FROM ghcr.io/astral-sh/uv:python3.13-trixie-slim@sha256:00e2b362982a5ce19eb3a51453ed76af92ccaaedccc0236fae83b27d994ae0f3 AS build

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Dependencies change far less often than the code, so they get their own layer and their
# own cache mount. Editing a source file then costs a rebuild of the last layer only.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=README.md,target=README.md \
    uv sync --locked --no-install-project --no-dev

COPY . /app
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-editable --no-dev


# Runtime stage: the virtualenv and the code, nothing else.
FROM python:3.13-slim-trixie@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90

# Static so a local build carries them too; the publish workflow adds version and revision.
LABEL org.opencontainers.image.title="marktplaats-monitor" \
      org.opencontainers.image.description="Watch Marktplaats, 2dehands and 2ememain searches and get a message within seconds of a new listing." \
      org.opencontainers.image.source="https://github.com/jasp-nerd/marktplaats-monitor" \
      org.opencontainers.image.url="https://github.com/jasp-nerd/marktplaats-monitor" \
      org.opencontainers.image.documentation="https://github.com/jasp-nerd/marktplaats-monitor/blob/main/docs/self-hosting.md" \
      org.opencontainers.image.licenses="MIT"

# curl is here for the health check and for the connection test in the troubleshooting
# guide, which is the first thing anyone reaches for when listings stop arriving.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 app \
    && useradd --system --create-home --uid 10001 --gid 10001 app

WORKDIR /app
COPY --from=build --chown=app:app /app/.venv /app/.venv
COPY --from=build --chown=app:app /app/src /app/src

# The privilege-dropping wrapper from docker/entrypoint.sh. It sits ahead of the real
# command on PATH, so the health check and `docker compose exec ... marktplaats-monitor status`
# also run as the app's user rather than as root.
COPY --chmod=755 docker/entrypoint.sh /app/bin/marktplaats-monitor

# The web host is 0.0.0.0 *inside the container* so the published port can reach it;
# docker-compose.yml maps it to the host's localhost only.
ENV PATH="/app/bin:/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    MARKTPLAATS_MONITOR_DB_PATH=/data/app.db \
    MARKTPLAATS_MONITOR_LOG_FORMAT=json \
    MARKTPLAATS_MONITOR_WEB_HOST=0.0.0.0

# Starting the app once fails the build if the virtualenv no longer fits this image, as when
# the two stages end up on different Python versions.
RUN /app/.venv/bin/marktplaats-monitor --version && mkdir -p /data && chown app:app /data
VOLUME ["/data"]

# No USER line on purpose: the container starts as root only long enough for the wrapper
# to hand /data to PUID:PGID (default 10001, the `app` user), then the app runs as that
# user. Anyone who wants no root at all can set `user: "10001:10001"` instead.

EXPOSE 8090

# Checks that the app came round the loop recently, not merely that a process exists —
# a poller can be alive and stuck, which is the failure worth catching.
HEALTHCHECK --interval=60s --timeout=10s --start-period=45s --retries=3 \
    CMD ["marktplaats-monitor", "heartbeat"]

ENTRYPOINT ["marktplaats-monitor"]
CMD ["run"]
