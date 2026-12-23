# Multi-stage All-in-One container for OPL AutoCast (opl-renderd + Python workbench + Node stage kit)
FROM rust:1-slim-bookworm AS rust-builder

WORKDIR /build
COPY runtime/opl-renderd/Cargo.toml runtime/opl-renderd/Cargo.lock ./
COPY runtime/opl-renderd/src ./src
RUN cargo build --release --locked --bins

FROM node:22-bookworm-slim AS runtime

ARG INSTALL_PLAYWRIGHT_CHROMIUM=0
ENV DEBIAN_FRONTEND=noninteractive \
    PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 \
      python3-pip \
      python3-venv \
      ffmpeg \
      libsndfile1 \
      fontconfig \
      fonts-noto-cjk \
      ca-certificates \
      curl \
      tini \
  && rm -rf /var/lib/apt/lists/*

COPY --from=rust-builder /build/target/release/opl-renderd /usr/local/bin/opl-renderd
COPY --from=rust-builder /build/target/release/opl-artifactd /usr/local/bin/opl-artifactd

WORKDIR /app
COPY . /app

RUN python3 -m venv /opt/opl-venv \
  && /opt/opl-venv/bin/pip install --no-cache-dir --upgrade pip \
  && /opt/opl-venv/bin/pip install --no-cache-dir -r /app/runtime/workbench/requirements.txt \
  && npm --prefix /app/runtime/workbench ci --omit=dev --no-audit --no-fund \
  && npm --prefix /app/runtime/workbench/templates/animation/paper_theatre ci --no-audit --no-fund \
  && if [ "${INSTALL_PLAYWRIGHT_CHROMIUM}" = "1" ]; then \
       /app/runtime/workbench/node_modules/.bin/playwright install --with-deps chromium; \
     fi \
  && cp /app/deploy/entrypoint-renderd.sh /usr/local/bin/entrypoint-renderd.sh \
  && chmod +x /usr/local/bin/entrypoint-renderd.sh \
  && mkdir -p /var/cache/opl-renderd-cas

ENV PATH="/opt/opl-venv/bin:${PATH}" \
    OPL_WORKBENCH_DIR=/app/runtime/workbench \
    OPL_NODE_BIN=/usr/local/bin/node \
    OPL_RENDERD_CAS_DIR=/var/cache/opl-renderd-cas \
    PORT=18930

EXPOSE 18930

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD curl -sf "http://127.0.0.1:${PORT:-18930}/healthz" >/dev/null

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/usr/local/bin/entrypoint-renderd.sh"]
