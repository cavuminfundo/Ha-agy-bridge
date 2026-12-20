from __future__ import annotations

import logging
import re
import socket

from zeroconf import ServiceInfo
from zeroconf.asyncio import AsyncZeroconf

logger = logging.getLogger(__name__)

SERVICE_TYPE = "_ha-agy-bridge._tcp.local."
_SAFE_LABEL_RE = re.compile(r"[^a-zA-Z0-9-]+")


def _detect_local_ipv4() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # TEST-NET-1 UDP connect selects the outbound interface without sending packets.
        sock.connect(("192.0.2.1", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


class DiscoveryBroadcaster:
    def __init__(
        self,
        api_port: int,
        version: str,
        ingress_slug: str = "ha_agy_bridge",
    ) -> None:
        self._api_port = api_port
        self._version = version
        self._ingress_slug = ingress_slug
        self._azc: AsyncZeroconf | None = None
        self._info: ServiceInfo | None = None

    async def start(self) -> None:
        if self._azc is not None:
            return
        host_label = _SAFE_LABEL_RE.sub("-", socket.gethostname()).strip("-") or "bridge"
        slug_label = _SAFE_LABEL_RE.sub("-", self._ingress_slug).strip("-") or "ha-agy-bridge"
        ip_addr = _detect_local_ipv4()
        info = ServiceInfo(
            type_=SERVICE_TYPE,
            name=f"{slug_label}-{host_label}.{SERVICE_TYPE}",
            addresses=[socket.inet_aton(ip_addr)],
            port=self._api_port,
            properties={
                "version": self._version,
                "api_port": str(self._api_port),
                "ingress_slug": self._ingress_slug,
            },
        )
        azc: AsyncZeroconf | None = None
        try:
            azc = AsyncZeroconf()
            await azc.async_register_service(info)
            self._azc = azc
            self._info = info
        except Exception as exc:
            logger.warning("mDNS discovery unavailable; continuing without broadcast: %s", exc)
            if azc is not None:
                try:
                    await azc.async_close()
                except Exception:
                    pass

    async def stop(self) -> None:
        azc = self._azc
        self._azc = None
        self._info = None
        if azc is None:
            return
        try:
            await azc.async_unregister_all_services()
        except Exception as exc:
            logger.warning("Failed to unregister mDNS service: %s", exc)
        finally:
            try:
                await azc.async_close()
            except Exception as exc:
                logger.warning("Failed to close AsyncZeroconf: %s", exc)
