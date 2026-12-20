ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base-debian:bookworm
FROM ${BUILD_FROM}

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    HOME=/data/home \
    PATH="/data/home/.local/bin:/opt/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        python3 \
        python3-venv \
        python3-pip \
        curl \
        ca-certificates \
        util-linux \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 agy \
    && useradd --uid 1000 --gid 1000 --home-dir /data/home --shell /usr/sbin/nologin --create-home agy

WORKDIR /usr/src/app

COPY pyproject.toml /usr/src/app/pyproject.toml
COPY backend/ /usr/src/app/backend/
COPY ha_agy_bridge/rootfs/ /

RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir /usr/src/app \
    && cp -r /usr/src/app/backend/src/ha_agy_bridge/static \
        "$(/opt/venv/bin/python -c 'import ha_agy_bridge, pathlib; print(pathlib.Path(ha_agy_bridge.__file__).parent / "static")')" \
    && chmod 0755 /usr/src/app/run.sh \
    && mkdir -p /data/home /data/config /data/slots \
    && chown -R agy:agy /data

ENTRYPOINT ["/usr/src/app/run.sh"]
