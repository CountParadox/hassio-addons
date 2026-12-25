# syntax=docker/dockerfile:1

# Python packages, at the exact versions and hashes in requirements.lock.
FROM python:3.13-slim-trixie AS packages
COPY requirements.lock /build/
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore \
        --require-hashes --only-binary :all: --target /packages -r /build/requirements.lock
# The bridge itself comes from the reviewed copy in vendor/, plus one patch.
COPY vendor/flvlib3/flvlib3 /packages/flvlib3
COPY vendor/reolink-unifi-protect/unifi /packages/unifi
COPY patches/apply.py /build/
RUN python /build/apply.py /packages \
    && python -m compileall -q /packages

# Same Debian release and FFmpeg 7.1 that upstream runs. No GPU drivers: the
# doorbell already sends H.264, so nothing needs a video encoder card.
FROM python:3.13-slim-trixie AS system
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ffmpeg netcat-openbsd \
    && rm -rf /var/lib/apt/lists/*

FROM system
ARG BUILD_VERSION=dev
ARG BUILD_ARCH=amd64
RUN useradd --system --no-create-home --shell /usr/sbin/nologin bridge
COPY --from=packages /packages /opt/packages
COPY launcher /opt/launcher
COPY vendor/reolink-unifi-protect/LICENSE /licenses/reolink-unifi-protect
COPY vendor/flvlib3/LICENSE /licenses/flvlib3
ENV PYTHONPATH=/opt/packages PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
LABEL io.hass.version="${BUILD_VERSION}" io.hass.type="app" io.hass.arch="${BUILD_ARCH}"
CMD ["python", "/opt/launcher/run.py"]
