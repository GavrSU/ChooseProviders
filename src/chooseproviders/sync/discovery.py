"""Автообнаружение устройств в локальной сети по общему токену.

UDP-broadcast/multicast на порт 8789. Пакет содержит имя, порт, адрес и хеш
токена. Устройства с одинаковым токеном добавляют друг друга сами.
"""

from __future__ import annotations

import hashlib
import json
import socket
import struct
import threading
import time
from typing import Callable

PORT = 8789
GROUP = "239.255.77.87"
MAGIC = "chooseproviders"
VERSION = 2
ANNOUNCE_EVERY = 45

LogFn = Callable[[str], None]


def token_hash(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()[:16]


class Discovery:
    def __init__(
        self,
        peer_name: str,
        port: int,
        token: str,
        advertise_url: str,
        on_peer: Callable[[str, str, str], None],
        log: LogFn | None = None,
    ):
        self.peer_name = peer_name
        self.port = port
        self.token = (token or "").strip()
        self.advertise_url = advertise_url
        self.on_peer = on_peer
        self.log = log or (lambda _: None)
        self.sock: socket.socket | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seen: dict[str, float] = {}
        self._seen_lock = threading.Lock()
        self._send_lock = threading.Lock()

    def start(self) -> bool:
        if self.sock is not None:
            return True
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("", PORT))
            try:
                sock.setsockopt(
                    socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                    struct.pack("4s4s", socket.inet_aton(GROUP), socket.inet_aton("0.0.0.0")),
                )
            except OSError:
                pass
            sock.settimeout(1.0)
            self.sock = sock
        except OSError as exc:
            self.log(f"Автопоиск в локальной сети недоступен (UDP {PORT}): {exc}")
            self.sock = None
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._listen, daemon=True, name="udp-discovery")
        self._thread.start()
        self.announce()
        self.log(f"Автопоиск: слушаю UDP {PORT} (сеть «{token_hash(self.token) or 'open'}»)")
        return True

    def stop(self) -> None:
        self._stop.set()
        sock = self.sock
        self.sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    # ------------------------------------------------------------------ отправка

    def _packet(self, kind: str) -> bytes:
        payload = {
            "magic": MAGIC,
            "v": VERSION,
            "kind": kind,
            "name": self.peer_name,
            "port": self.port,
            "url": self.advertise_url,
            "token": token_hash(self.token),
        }
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def _send(self, kind: str) -> None:
        sock = self.sock
        if sock is None:
            return
        data = self._packet(kind)
        with self._send_lock:
            for target in (("255.255.255.255", PORT), (GROUP, PORT)):
                try:
                    sock.sendto(data, target)
                except OSError:
                    continue

    def announce(self) -> None:
        self._send("hello")

    def scan(self) -> None:
        """Попросить всех ответить; ответы придут в слушающий поток."""
        self._send("discover")

    # ------------------------------------------------------------------ приём

    def _listen(self) -> None:
        while not self._stop.is_set():
            sock = self.sock
            if sock is None:
                return
            try:
                data, addr = sock.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                return
            try:
                self._handle(data, addr)
            except Exception as exc:  # noqa: BLE001
                self.log(f"Автопоиск: пропущен пакет ({exc})")

    def _handle(self, data: bytes, addr: tuple[str, int]) -> None:
        payload = json.loads(data.decode("utf-8"))
        if payload.get("magic") != MAGIC:
            return
        if int(payload.get("v") or 0) < VERSION:
            return
        if str(payload.get("token") or "") != token_hash(self.token):
            return
        name = str(payload.get("name") or "").strip()
        url = str(payload.get("url") or "").strip()
        port = int(payload.get("port") or 0)
        if not url:
            url = f"http://{addr[0]}:{port}" if port else ""
        if not url:
            return
        if name == self.peer_name and url == self.advertise_url:
            return
        kind = payload.get("kind")
        if kind == "discover":
            self._reply(addr)
        with self._seen_lock:
            now = time.time()
            last = self._seen.get(url, 0.0)
            if now - last < 5:
                return
            self._seen[url] = now
        self.on_peer(name, url, "автопоиск")

    def _reply(self, addr: tuple[str, int]) -> None:
        sock = self.sock
        if sock is None:
            return
        try:
            with self._send_lock:
                sock.sendto(self._packet("hello"), addr)
        except OSError:
            pass
