from __future__ import annotations

import asyncio
import logging
import signal
from datetime import datetime, timedelta

import uvicorn

from . import __version__
from .agy_server import AgyServerManager, ServerState
from .api_ingress import create_ingress_app
from .api_openai import create_openai_app
from .auth import AuthManager
from .config import Settings, load_settings
from .discovery import DiscoveryBroadcaster
from .updater import UpdaterManager
from .warm_pool import PoolState, WarmPool

logger = logging.getLogger(__name__)


def _seconds_until_next_hour(target_hour: int = 4) -> float:
    now = datetime.now()
    next_run = now.replace(hour=target_hour, minute=0, second=0, microsecond=0)
    if next_run <= now:
        next_run += timedelta(days=1)
    return max(1.0, (next_run - now).total_seconds())


async def _nightly_update_loop(updater_mgr: UpdaterManager) -> None:
    try:
        while True:
            await asyncio.sleep(_seconds_until_next_hour(4))
            try:
                status = await updater_mgr.check_update()
                if status.update_available:
                    result = await updater_mgr.perform_update()
                    logger.info("Nightly update finished: success=%s rolled_back=%s", result.success, result.rolled_back)
            except Exception as exc:
                logger.warning("Nightly update check failed: %s", exc)
    except asyncio.CancelledError:
        raise


def _build_uvicorn_server(app: object, port: int, log_level: str) -> uvicorn.Server:
    config = uvicorn.Config(
        app=app,  # type: ignore[arg-type]
        host="0.0.0.0",
        port=port,
        log_level=log_level.lower(),
        access_log=False,
    )
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    return server


async def run(settings: Settings | None = None) -> None:
    cfg = settings or load_settings()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    server_mgr = AgyServerManager(cfg)
    warm_pool = WarmPool(cfg)
    auth_mgr = AuthManager(cfg)
    updater_mgr = UpdaterManager(cfg, server_mgr, warm_pool, auth_mgr)
    discovery = DiscoveryBroadcaster(api_port=cfg.api_port, version=__version__)

    openai_app = create_openai_app(cfg, server_mgr, warm_pool, auth_mgr, updater_mgr=updater_mgr)
    ingress_app = create_ingress_app(cfg, server_mgr, warm_pool, auth_mgr, updater_mgr)
    openai_server = _build_uvicorn_server(openai_app, cfg.api_port, cfg.log_level)
    ingress_server = _build_uvicorn_server(ingress_app, cfg.ingress_port, cfg.log_level)

    loop = asyncio.get_running_loop()

    def _request_shutdown() -> None:
        openai_server.should_exit = True
        ingress_server.should_exit = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_shutdown)
        except NotImplementedError:
            pass

    nightly_task: asyncio.Task[None] | None = None
    try:
        recovered = await updater_mgr.recover_from_backup_if_needed()
        if recovered:
            logger.warning("Recovered agy binary from backup during startup")

        auth_status = await auth_mgr.get_status()
        if cfg.update_policy == "on_start":
            update_status = await updater_mgr.check_update()
            if update_status.update_available:
                update_result = await updater_mgr.perform_update()
                logger.info(
                    "on_start update finished: success=%s rolled_back=%s",
                    update_result.success,
                    update_result.rolled_back,
                )
                auth_status = await auth_mgr.get_status()

        if updater_mgr.cached_status()["cli_version"] is None:
            try:
                await updater_mgr.get_current_version()
            except Exception as exc:
                logger.warning("Startup CLI version check failed: %s", exc)

        if auth_status.authenticated:
            if server_mgr.state != ServerState.RUNNING:
                await server_mgr.start()
            if warm_pool.status().get("state") != PoolState.RUNNING.value:
                await warm_pool.start()
        else:
            logger.info("AWAITING_LOGIN: Ingress UI ready on port %d", cfg.ingress_port)

        if cfg.update_policy == "nightly":
            nightly_task = asyncio.create_task(_nightly_update_loop(updater_mgr))

        await discovery.start()
        await asyncio.gather(openai_server.serve(), ingress_server.serve())
    finally:
        if nightly_task is not None:
            nightly_task.cancel()
            await asyncio.gather(nightly_task, return_exceptions=True)
        await discovery.stop()
        await warm_pool.pause_and_stop(cfg.drain_timeout_s)
        await server_mgr.stop()
        await auth_mgr.cancel_login()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
