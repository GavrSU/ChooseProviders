from __future__ import annotations

import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Sequence
from urllib.parse import parse_qs, urlparse

import httpx

from ..models import Snapshot

LogFn = Callable[[str], None]
MAX_BODY = 32 * 1024 * 1024


def _normalize(peer: str) -> str:
    peer = peer.strip().rstrip("/")
    if not peer:
        return peer
    if "://" not in peer:
        peer = "http://" + peer
    return peer


class PeerServer:
    """HTTP-сервер, отдающий свои снимки напрямую другим клиентам."""

    def __init__(
        self,
        host: str,
        port: int,
        token: str,
        peer_name: str,
        snapshot_provider: Callable[[datetime | None], list[Snapshot]],
        on_receive: Callable[[list[Snapshot]], int],
        log: LogFn | None = None,
        on_peer: Callable[[str, str, str], None] | None = None,
        network_provider: Callable[[], dict] | None = None,
        on_parse_request: Callable[[str], None] | None = None,
    ):
        self.host = host
        self.port = port
        self.token = token
        self.peer_name = peer_name
        self.snapshot_provider = snapshot_provider
        self.on_receive = on_receive
        self.log = log or (lambda _: None)
        self.on_peer = on_peer or (lambda _name, _address, _url: None)
        self.network_provider = network_provider or (lambda: {})
        self.on_parse_request = on_parse_request or (lambda _name: None)
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ server

    @property
    def running(self) -> bool:
        return self._httpd is not None

    def start(self) -> bool:
        if self._httpd is not None:
            return True
        handler = _make_handler(self)
        try:
            self._httpd = ThreadingHTTPServer((self.host, self.port), handler)
        except OSError as exc:
            self.log(f"Сервер синхронизации не запущен ({self.host}:{self.port}): {exc}")
            self._httpd = None
            return False
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True, name="peer-server")
        self._thread.start()
        self.log(f"Сервер синхронизации слушает {self.host}:{self.port}")
        return True

    def stop(self) -> None:
        if self._httpd is None:
            return
        self._httpd.shutdown()
        self._httpd.server_close()
        self._httpd = None
        self._thread = None

    # ------------------------------------------------------------------ routes

    def authorized(self, headers) -> bool:
        if not self.token:
            return True
        return headers.get("X-Peer-Token", "") == self.token

    def _record_peer(self, request: BaseHTTPRequestHandler, fallback: str = "") -> None:
        """Запомнить, кто к нам обращался — для списка подключённых компьютеров."""
        if self.token and request.headers.get("X-Peer-Token", "") != self.token:
            return
        try:
            name = request.headers.get("X-Peer-Name", "").strip() or fallback
            address = request.client_address[0] if request.client_address else ""
            url = request.headers.get("X-Peer-Url", "").strip()
            if name or address:
                self.on_peer(name, address, url)
        except Exception as exc:  # noqa: BLE001 — список не должен ронять сервер
            self.log(f"Не удалось запомнить пира: {exc}")

    def handle_get(self, request: BaseHTTPRequestHandler) -> None:
        parsed = urlparse(request.path)
        if parsed.path == "/v1/ping":
            self._record_peer(request)
            payload = {
                "peer": self.peer_name,
                "service": "chooseproviders",
                "role": "desktop",
            }
            try:
                info = self.network_provider()
                if info.get("prices"):
                    payload["prices"] = info["prices"]
            except Exception as exc:  # noqa: BLE001 — пинг не должен падать
                self.log(f"Не удалось собрать состояние цен: {exc}")
            self._send(request, 200, payload)
            return
        if parsed.path == "/v1/snapshots":
            if not self.authorized(request.headers):
                self._send(request, 401, {"error": "bad token"})
                return
            self._record_peer(request)
            since = None
            raw_since = parse_qs(parsed.query).get("since", [None])[0]
            if raw_since:
                try:
                    since = datetime.fromisoformat(raw_since)
                except ValueError:
                    since = None
            snapshots = self.snapshot_provider(since)
            self._send(request, 200, {"snapshots": [s.to_json() for s in snapshots]})
            return
        if parsed.path == "/v1/network":
            if not self.authorized(request.headers):
                self._send(request, 401, {"error": "bad token"})
                return
            self._record_peer(request)
            payload = {
                "peer": self.peer_name,
                "service": "chooseproviders",
                "role": "desktop",
            }
            try:
                payload.update(self.network_provider())
            except Exception as exc:  # noqa: BLE001
                self.log(f"Не удалось собрать состояние сети: {exc}")
            self._send(request, 200, payload)
            return
        self._send(request, 404, {"error": "not found"})

    def handle_post(self, request: BaseHTTPRequestHandler) -> None:
        parsed = urlparse(request.path)
        if parsed.path == "/v1/parse":
            if not self.authorized(request.headers):
                self._send(request, 401, {"error": "bad token"})
                return
            self._record_peer(request)
            name = request.headers.get("X-Peer-Name", "").strip() or "устройство"
            try:
                self.on_parse_request(name)
            except Exception as exc:  # noqa: BLE001
                self.log(f"Запрос на обновление цен не принят: {exc}")
                self._send(request, 500, {"error": "internal"})
                return
            self._send(request, 200, {"ok": True})
            return
        if parsed.path != "/v1/snapshots":
            self._send(request, 404, {"error": "not found"})
            return
        if not self.authorized(request.headers):
            self._send(request, 401, {"error": "bad token"})
            return
        try:
            length = int(request.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            self._send(request, 413, {"error": "bad body size"})
            return
        try:
            payload = json.loads(request.rfile.read(length).decode("utf-8"))
            items = payload.get("snapshots", [])
            snapshots = [Snapshot.from_json(item) for item in items]
        except (ValueError, TypeError, KeyError) as exc:
            self._send(request, 400, {"error": f"bad payload: {exc}"})
            return
        authors = [s.author for s in snapshots if s.author]
        self._record_peer(request, authors[0] if authors else "")
        try:
            new_count = self.on_receive(snapshots)
        except Exception as exc:  # noqa: BLE001
            self.log(f"Ошибка приёма снимков: {exc}")
            self._send(request, 500, {"error": "internal"})
            return
        self._send(request, 200, {"received": len(snapshots), "new": new_count})

    @staticmethod
    def _send(request: BaseHTTPRequestHandler, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request.send_response(code)
        request.send_header("Content-Type", "application/json; charset=utf-8")
        request.send_header("Content-Length", str(len(body)))
        request.send_header("Cache-Control", "no-store")
        request.end_headers()
        request.wfile.write(body)


def _make_handler(owner: PeerServer):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:  # noqa: N802
            owner.handle_get(self)

        def do_POST(self) -> None:  # noqa: N802
            owner.handle_post(self)

        def log_message(self, fmt: str, *args) -> None:
            return

    return Handler


class DirectTransport:
    """Прямое соединение с другими клиентами по HTTP (Tailscale, LAN, проброс порта)."""

    name = "прямое"

    def __init__(
        self,
        peers: Sequence[str],
        token: str = "",
        log: LogFn | None = None,
        timeout: float = 8.0,
        peer_name: str = "",
        advertise_url: str = "",
    ):
        self.peers = [p for p in (_normalize(p) for p in peers) if p]
        self.token = token
        self.log = log or (lambda _: None)
        self.timeout = timeout
        self.peer_name = peer_name
        self.advertise_url = advertise_url

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.token:
            headers["X-Peer-Token"] = self.token
        if self.peer_name:
            headers["X-Peer-Name"] = self.peer_name
        if self.advertise_url:
            headers["X-Peer-Url"] = self.advertise_url
        return headers

    def ping_all(self) -> dict[str, str | None]:
        """Проверить, кто из настроенных пиров сейчас в сети."""
        results: dict[str, str | None] = {}
        for peer in self.peers:
            try:
                response = httpx.get(
                    f"{peer}/v1/ping", headers=self._headers(), timeout=self.timeout
                )
                response.raise_for_status()
                results[peer] = str(response.json().get("peer") or "")
            except (httpx.HTTPError, ValueError):
                results[peer] = None
        return results

    def pull(self) -> list[Snapshot]:
        snapshots: list[Snapshot] = []
        for peer in self.peers:
            try:
                response = httpx.get(
                    f"{peer}/v1/snapshots",
                    headers=self._headers(),
                    timeout=self.timeout,
                )
                response.raise_for_status()
                items = response.json().get("snapshots", [])
                for item in items:
                    try:
                        snapshots.append(Snapshot.from_json(item))
                    except ValueError as exc:
                        self.log(f"{peer}: пропущен битый снимок ({exc})")
            except (httpx.HTTPError, ValueError) as exc:
                self.log(f"{peer}: недоступен ({exc.__class__.__name__})")
        return snapshots

    def request_parse(self) -> int:
        """Попросить компьютеры в сети спарсить сайт прямо сейчас."""
        asked = 0
        for peer in self.peers:
            try:
                response = httpx.post(
                    f"{peer}/v1/parse",
                    json={},
                    headers=self._headers(),
                    timeout=min(self.timeout, 6.0),
                )
                response.raise_for_status()
                asked += 1
            except httpx.HTTPError as exc:
                self.log(f"{peer}: просьба обновить цены не дошла ({exc.__class__.__name__})")
        return asked

    def push(self, snapshots: Sequence[Snapshot]) -> int:
        if not snapshots:
            return 0
        sent = 0
        batch_size = 25
        payload_all = [s.to_json() for s in snapshots]
        for peer in self.peers:
            for start in range(0, len(payload_all), batch_size):
                batch = payload_all[start : start + batch_size]
                try:
                    response = httpx.post(
                        f"{peer}/v1/snapshots",
                        json={"snapshots": batch},
                        headers=self._headers(),
                        timeout=self.timeout,
                    )
                    response.raise_for_status()
                    sent += len(batch)
                except httpx.HTTPError as exc:
                    self.log(f"{peer}: отправка не удалась ({exc.__class__.__name__})")
                    break
        return sent
