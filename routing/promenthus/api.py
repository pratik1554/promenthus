"""Promenthus HTTP API entry point: create_server and CLI main.

Server plumbing, AppState and Handler live in promenthus.server; simulator burners live in
promenthus.simulator. Key names are re-exported here for backward compatibility.
"""

import argparse
import logging
import os

from . import __version__
from .binding import load_isolated_core
from .collector import Monitoring, PersistenceError
from .rules import RULES_PATH
from .router import Router
from .server import AppState, Handler, Server, _prom_name
from .store import DEFAULT_DB_PATH, Store

__all__ = [
    "AppState",
    "Server",
    "Handler",
    "PersistenceError",
    "RULES_PATH",
    "create_server",
    "main",
    "__version__",
]

logger = logging.getLogger("promenthus.api")

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def _parse_origins(value):
    if not value:
        return []
    items = value.split(",") if isinstance(value, str) else value
    return [str(s).strip().rstrip("/") for s in items if str(s).strip()]


def create_server(
    host="127.0.0.1",
    port=8300,
    interval=2.0,
    collector=True,
    token=None,
    db_path=None,
    enable_simulate=None,
    allowed_origins=None,
):
    if enable_simulate is None:
        enable_simulate = host in LOOPBACK_HOSTS
    origins = _parse_origins(allowed_origins)
    if not origins:
        origins = _parse_origins(os.environ.get("PROMENTHUS_ALLOWED_ORIGINS", ""))
    state = AppState(enable_simulate=enable_simulate, allowed_origins=origins)
    state.core = load_isolated_core()
    state.router = Router.from_config()
    state.token = token
    resolved_db = db_path or os.environ.get("PROMENTHUS_DB_PATH") or str(DEFAULT_DB_PATH)
    state.store = Store(resolved_db)
    try:
        state.store.restore_series(state.core)
    except Exception:
        logger.exception("restoring series from SQLite failed")
    saved_stats = state.store.load_meta("stats") or {}
    if isinstance(saved_stats, dict) and saved_stats:
        with state.stats_lock:
            for key in ("samples_ingested", "alerts_routed"):
                if isinstance(saved_stats.get(key), (int, float)):
                    state.stats[key] = int(saved_stats[key])
    state.monitoring = Monitoring(
        state.core,
        state.router,
        interval=interval,
        stats_bump=state.bump_stats,
        store=state.store,
        stats_provider=state.read_counters,
    )
    server = Server((host, port), Handler)
    server.app = state
    server.monitoring = state.monitoring
    server.store = state.store
    if collector:
        state.monitoring.start()
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(prog="promenthus-api", description="Promenthus HTTP API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8300)
    parser.add_argument("--interval", type=float, default=2.0, help="host collector interval in seconds")
    parser.add_argument("--no-collector", action="store_true", help="disable the host collector")
    parser.add_argument("--token", default=os.environ.get("PROMENTHUS_TOKEN"), help="API token (or PROMENTHUS_TOKEN)")
    parser.add_argument("--db-path", default=os.environ.get("PROMENTHUS_DB_PATH"), help="SQLite database path")
    parser.add_argument(
        "--enable-simulate",
        action="store_true",
        default=os.environ.get("PROMENTHUS_ENABLE_SIMULATE", "").lower() in ("1", "true", "yes"),
        help="enable the load simulator (required on non-loopback binds)",
    )
    parser.add_argument(
        "--allowed-origins",
        default=os.environ.get("PROMENTHUS_ALLOWED_ORIGINS", ""),
        help="comma-separated extra allowed Origin values (or PROMENTHUS_ALLOWED_ORIGINS)",
    )
    args = parser.parse_args(argv)

    if args.host not in LOOPBACK_HOSTS and not args.token:
        print("WARNING: binding to a non-loopback address without --token exposes the API to the network")

    server = create_server(
        args.host,
        args.port,
        interval=args.interval,
        collector=not args.no_collector,
        token=args.token,
        db_path=args.db_path,
        enable_simulate=True if args.enable_simulate else None,
        allowed_origins=args.allowed_origins or None,
    )
    print(f"promenthus api listening on http://{args.host}:{server.server_address[1]}")
    print(f"core: {server.app.core.version()}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
