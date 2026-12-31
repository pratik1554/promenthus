# Multi-stage build for Promenthus (Ubuntu 24.04 LTS base).
# Stage 1 builds the C library (running the C test suite) and compiles the TypeScript UI.
FROM ubuntu:24.04 AS builder

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential clang cmake ninja-build nodejs npm \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
COPY CMakeLists.txt ./
COPY core ./core
COPY ui ./ui

# C core (Linux /proc sampler) + ctest (unit + concurrency stress)
RUN cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_C_COMPILER=clang -DPROMENTHUS_BUILD_BENCHMARKS=OFF \
    && cmake --build build \
    && ctest --test-dir build --output-on-failure

# TypeScript UI (tsc-only, produces ui/dist)
RUN cd ui && npm install --no-audit --no-fund && npm run build

# Stage 2 — minimal runtime: only Python 3 stdlib + built artifacts.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -r promenthus && useradd -r -g promenthus -d /var/lib/promenthus promenthus \
    && mkdir -p /data && chown promenthus:promenthus /data

WORKDIR /app
COPY --from=builder /src/build/libpromenthus-core.so /app/lib/libpromenthus-core.so
COPY routing/promenthus /app/routing/promenthus
COPY routing/rules.json routing/receivers.json /app/routing/
COPY --from=builder /src/ui/dist /app/ui/dist
# Rules CRUD persists routing/rules.json via a same-directory tmp file + os.replace,
# so the unprivileged runtime user needs write access to that directory.
RUN chown promenthus:promenthus /app/routing /app/routing/rules.json

ENV PYTHONDONTWRITEBYTECODE=1 \
    PROMENTHUS_CORE_PATH=/app/lib/libpromenthus-core.so \
    PROMENTHUS_DB_PATH=/data/promenthus.db

# api.py resolves ui/dist as <repo-root>/ui/dist where repo root is parents[2] of
# routing/promenthus/binding.py == /app here, so /app/ui/dist matches the layout.
VOLUME ["/data"]
EXPOSE 8300
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8300/healthz', timeout=3)"]
USER promenthus

WORKDIR /app/routing
# Set PROMENTHUS_TOKEN in your environment for non-loopback production use (see docker-compose.yml).
CMD ["python3", "-m", "promenthus.api", "--host", "0.0.0.0"]
