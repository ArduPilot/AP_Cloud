# --- stage 1: build the video viewer from a pinned AP_CameraGimbal commit (source is not vendored)
FROM node:24-slim AS viewer
ARG VIEWER_REPO=https://github.com/ArduPilot/AP_CameraGimbal.git
ARG VIEWER_COMMIT=09eb353ec16f3eac6dc476a90736eb8a600bf861
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN git init -q . && git remote add origin "$VIEWER_REPO" \
    && git fetch -q --depth 1 origin "$VIEWER_COMMIT" && git checkout -q FETCH_HEAD
WORKDIR /src/tools/viewer
RUN npm ci --no-audit --no-fund
ENV VIEWER_BASE_PATH=/viewer/
RUN npm run build

# --- stage 2: the app (used for both the `app` and `worker` services)
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    APCLOUD_DATA_DIR=/data \
    APCLOUD_SHIPPED_PROCESSORS_DIR=/app/processors \
    APCLOUD_VIEWER_DIR=/app/viewer
# ffmpeg: video thumbnails/probing. util-linux: `unshare` gives processors no network.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg util-linux \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml README.md ./
COPY app ./app
RUN pip install --no-cache-dir .
COPY processors ./processors
COPY --from=viewer /src/tools/viewer/dist ./viewer
RUN adduser --disabled-password --gecos "" --uid 10001 appuser \
    && mkdir -p /data && chown appuser:appuser /data
USER appuser
VOLUME /data
EXPOSE 8000
CMD ["ap-cloud", "serve", "--host", "0.0.0.0"]
