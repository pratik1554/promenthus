# Deploying Promenthus (Docker, Linux systemd, Windows Service / Startup)

Promenthus ships with zero Python runtime dependencies — it needs a built C library
(`libpromenthus-core.so` on Linux, `promenthus-core.dll` on Windows) and built UI files (`ui/dist`).

## 1. Docker (Linux container, Ubuntu 24.04 base)

The multi-stage `Dockerfile` builds and runs C tests (`ctest`) and compiles the TypeScript UI in a
builder stage; the runtime image contains only `python3` and the built artifacts.

```bash
docker build -t promenthus:latest .
docker run -d --name promenthus \
  -p 8300:8300 \
  -e PROMENTHUS_TOKEN="$(openssl rand -hex 24)" \
  -v promenthus-data:/data \
  promenthus:latest
```

Open `http://localhost:8300` and click the topbar **key icon** to enter `PROMENTHUS_TOKEN` in the UI.

Or with Docker Compose (reads `.env` or shell environment):

```bash
PROMENTHUS_TOKEN="$(openssl rand -hex 24)" docker compose up -d --build
docker compose logs -f promenthus
docker compose down
```

Notes:
- SQLite data persists in the `/data` volume (`PROMENTHUS_DB_PATH=/data/promenthus.db`).
- The load simulator is disabled by default in containers (non-loopback bind) — set
  `PROMENTHUS_ENABLE_SIMULATE=1` explicitly if you want the demo buttons to start load bursts.

## 2. Linux `systemd` service (Ubuntu 24.04 bare metal / VM)

```bash
# Build on the host
sudo apt-get update && sudo apt-get install -y build-essential cmake ninja-build python3 nodejs npm
bash scripts/build.sh

# Create a dedicated service account and directories
sudo useradd --system --home /var/lib/promenthus --shell /usr/sbin/nologin promenthus || true
sudo mkdir -p /opt/promenthus /var/lib/promenthus
sudo cp -r build routing ui /opt/promenthus/
sudo cp routing/rules.json routing/receivers.json /opt/promenthus/routing/
sudo chown -R promenthus:promenthus /var/lib/promenthus
# Allow UI rules CRUD to write rules.json under the unit's sandbox (ReadWritePaths):
sudo chown promenthus:promenthus /opt/promenthus/routing

# Edit token in deploy/promenthus.service (or use an EnvironmentFile drop-in), then install:
sudo cp deploy/promenthus.service /etc/systemd/system/promenthus.service
sudo nano /etc/systemd/system/promenthus.service  # set PROMENTHUS_TOKEN
sudo systemctl daemon-reload
sudo systemctl enable --now promenthus
sudo systemctl status promenthus
curl http://127.0.0.1:8300/api/health
```

Logs: `journalctl -u promenthus -f`. SQLite DB: `/var/lib/promenthus/promenthus.db`.

## 3. Windows Server / Windows 11 (autostart service-like deployment)

`python.exe` is not a native Windows Service binary, so plain `sc.exe create` pointing directly at
`python.exe` fails to start (error 1053). Two reliable zero-dependency options:

### Option A — Task Scheduler at boot (no third-party tools)

Create a small launcher script `C:\promenthus\run-promenthus.cmd`:

```cmd
@echo off
cd /d C:\promenthus\routing
C:\Python313\python.exe -m promenthus.api --host 0.0.0.0 --port 8300 --token YOUR_SECRET_TOKEN
```

Register it to run at system startup (run from an elevated Administrator `cmd.exe`):

```cmd
schtasks /Create /TN "Promenthus" /SC ONSTART /RU SYSTEM /F /TR "\"C:\promenthus\run-promenthus.cmd\""
schtasks /Run /TN "Promenthus"
schtasks /Query /TN "Promenthus" /V /FO LIST
```

Stop: `schtasks /End /TN "Promenthus"` (and end the child `python.exe` process if needed via Task Manager).

### Option B — NSSM (wraps python as a true Windows Service)

Download [NSSM](https://nssm.cc/) (official third-party tool), then from elevated `cmd`:

```cmd
nssm install Promenthus "C:\Python313\python.exe" "-m promenthus.api --host 0.0.0.0 --port 8300 --token YOUR_SECRET_TOKEN"
nssm set Promenthus AppDirectory "C:\promenthus\routing"
nssm set Promenthus AppEnvironmentExtra PROMENTHUS_DB_PATH=C:\promenthus-data\promenthus.db
nssm set Promenthus AppExit Default Restart
nssm start Promenthus
```

(`PROMENTHUS_DB_PATH` directory must exist and be writable by the service account.)

## 4. Reverse proxy, healthchecks and mount override

- **Healthchecks (`/healthz`)**: `GET /healthz` never requires a token and returns only
  `{"status": "ok"}` or `{"status": "degraded"}` — ideal for Docker, Kubernetes probes and load balancers.
  (The `Dockerfile` already uses it for `HEALTHCHECK`.) Detailed diagnostics stay at `/api/health`.
- **Reverse proxy behind HTTPS (Nginx / Caddy)**:
  - If the proxy passes the original `Host` header through (`proxy_set_header Host $host;`), Promenthus accepts
    browser `Origin` values whose host:port matches `Host` automatically (HTTPS `Origin` supported).
  - If the proxy rewrites `Host` to an internal address, add `--allowed-origins https://monitor.example.com` to
    `ExecStart` (or set `Environment=PROMENTHUS_ALLOWED_ORIGINS=https://monitor.example.com` in a systemd drop-in,
    or `PROMENTHUS_ALLOWED_ORIGINS` in `docker-compose.yml`).
- **Monitored disk mount (`PROMENTHUS_DISK_PATH`)**: defaults to `C:\` on Windows hosts and `/` on Linux
  (and inside Linux containers). On Linux servers set `PROMENTHUS_DISK_PATH=/data` (and bind-mount `/data`
  into the container if using Docker, e.g. `-v /data:/data -e PROMENTHUS_DISK_PATH=/data`) to monitor a data volume.
  Disk throughput/IOPS continue to cover all physical disks.

