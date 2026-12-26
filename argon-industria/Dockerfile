ARG BUILD_FROM=ghcr.io/home-assistant/base:3.23

FROM ${BUILD_FROM}

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# The base image is labeled io.hass.type=base; Supervisor's own value is "app".
LABEL io.hass.type="app"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}"

# cc2538-bsl is not on PyPI, and its last tag (2.1, 2016) predates the CC2652P.
ARG CC2538_BSL_COMMIT=70cb9f702c3c97c2978e0706556fc15c05ca2c9a

COPY requirements.txt /tmp/requirements.txt
RUN apk add --no-cache python3 py3-pip tzdata \
    && python3 -m venv /opt/venv \
    && pip install --no-cache-dir -r /tmp/requirements.txt \
    && SETUPTOOLS_SCM_PRETEND_VERSION_FOR_CC2538_BSL=2.1.post1 \
        pip install --no-cache-dir \
        "https://github.com/JelmerT/cc2538-bsl/archive/${CC2538_BSL_COMMIT}.tar.gz" \
    && rm /tmp/requirements.txt

WORKDIR /app
COPY app.py firmware.py flasher.py oled.py ./
COPY static/ ./static/
COPY rootfs /

RUN chmod a+x /etc/s6-overlay/s6-rc.d/argon-industria/run \
    /etc/s6-overlay/s6-rc.d/argon-industria/finish

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD ["curl", "-fs", "-o", "/dev/null", "http://127.0.0.1:8099/health"]
