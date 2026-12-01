"""Сетевые адреса компьютера: для автопоиска и заголовка X-Peer-Url."""

from __future__ import annotations

import ipaddress
import socket


def _is_usable(ip: str) -> bool:
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return (
        address.version == 4
        and not address.is_loopback
        and not address.is_link_local
        and not address.is_multicast
    )


def local_ips() -> list[str]:
    found: list[str] = []
    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None, socket.AF_INET):
            ip = info[4][0]
            if _is_usable(ip) and ip not in found:
                found.append(ip)
    except OSError:
        pass
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("8.8.8.8", 80))
            ip = probe.getsockname()[0]
            if _is_usable(ip) and ip not in found:
                found.append(ip)
        finally:
            probe.close()
    except OSError:
        pass
    return found


def _rank(ip: str) -> tuple[int, str]:
    # Tailscale важнее локальной сети: он работает и за пределами дома.
    if ip.startswith("100."):
        return (0, ip)
    if ip.startswith("192.168.") or ip.startswith("10.") or ip.startswith("172."):
        return (1, ip)
    return (2, ip)


def local_ip() -> str:
    addresses = local_ips()
    return min(addresses, key=_rank) if addresses else "127.0.0.1"


def local_url(port: int) -> str:
    return f"http://{local_ip()}:{port}"


def is_loopback_url(url: str) -> bool:
    from urllib.parse import urlparse

    host = urlparse(url if "://" in url else "http://" + url).hostname or ""
    return host in {"127.0.0.1", "localhost", "::1"}
