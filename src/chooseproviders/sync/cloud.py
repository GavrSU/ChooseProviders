"""Облачная mesh-сеть по общему токену.

Все приложения с одинаковым токеном подписываются на один и тот же набор
MQTT-топиков публичного брокера. Присутствие и снимки шифруются AES-GCM ключом,
выведенным из токена, поэтому брокер видит только зашифрованные блобы, а войти
в «комнату» можно только зная токен.

Это транспорт для случая, когда устройства за NAT и не видят друг друга напрямую:
данные идут через брокер, а не по прямому HTTP.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import zlib
from dataclasses import dataclass, field
from typing import Callable, Sequence
from urllib.parse import urlparse

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from paho.mqtt import client as mqtt_client

from ..models import Snapshot

DEFAULT_BROKER = "ssl://broker.hivemq.com:8883"
PRESENCE_EVERY = 40
STALE_AFTER = 180
MAX_BATCH = 4

LogFn = Callable[[str], None]


def room_for(token: str) -> str:
    return hashlib.sha256(b"chooseproviders-cloud-v1:" + token.encode("utf-8")).hexdigest()[:32]


def key_for(token: str) -> bytes:
    material = hashlib.sha256(token.encode("utf-8")).hexdigest().encode("ascii")
    return hashlib.pbkdf2_hmac(
        "sha256", material, b"chooseproviders-cloud-key-v1", 20_000, 32
    )


def seal(key: bytes, payload: dict) -> bytes:
    raw = zlib.compress(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 6
    )
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, raw, None)


def open_sealed(key: bytes, payload: bytes) -> dict:
    if len(payload) < 13:
        raise ValueError("short payload")
    nonce = payload[:12]
    raw = AESGCM(key).decrypt(nonce, payload[12:], None)
    return json.loads(zlib.decompress(raw).decode("utf-8"))


@dataclass
class CloudPeer:
    id: str
    name: str
    url: str
    seen_at: float
    role: str = ""
    prices: dict = field(default_factory=dict)

    @property
    def online(self) -> bool:
        return time.time() - self.seen_at <= STALE_AFTER


class CloudRelay:
    name = "облако"

    def __init__(
        self,
        token: str,
        peer_name: str,
        broker: str = DEFAULT_BROKER,
        log: LogFn | None = None,
        on_snapshots: Callable[[list[Snapshot], str], int] | None = None,
        on_presence: Callable[[CloudPeer], None] | None = None,
        snapshot_provider: Callable[[], Sequence[Snapshot]] | None = None,
        advertise_url: str = "",
        role: str = "desktop",
        state_provider: Callable[[], dict] | None = None,
        on_parse_request: Callable[[str], None] | None = None,
    ):
        self.token = token.strip()
        self.peer_name = peer_name
        self.broker = (broker or DEFAULT_BROKER).strip()
        self.log = log or (lambda _: None)
        self.on_snapshots = on_snapshots or (lambda _snapshots, _name: 0)
        self.on_presence = on_presence or (lambda _peer: None)
        self.snapshot_provider = snapshot_provider or (lambda: [])
        self.advertise_url = advertise_url
        self.role = role
        self.state_provider = state_provider or (lambda: {})
        self.on_parse_request = on_parse_request or (lambda _name: None)

        self.connected = False
        self.last_error = ""
        self.last_connected_at = 0.0
        self.client: mqtt_client.Client | None = None
        self._stop = threading.Event()
        self._presence_thread: threading.Thread | None = None
        self._peers: dict[str, CloudPeer] = {}
        self._peers_lock = threading.Lock()
        self._published: set[str] = set()
        self._published_lock = threading.Lock()
        self._last_request_reply = 0.0
        self._device_id = hashlib.sha256(
            f"{peer_name}:{os.getpid()}:{time.time()}".encode()
        ).hexdigest()[:12]
        self._key = key_for(self.token) if self.token else b""
        room = room_for(self.token) if self.token else ""
        base = f"chooseproviders/v1/{room}"
        self.topic_data = f"{base}/data"
        self.topic_presence = f"{base}/presence"
        self.topic_presence_sub = f"{base}/presence/+"
        self.topic_request = f"{base}/request"

    # ------------------------------------------------------------------ жизнь

    def start(self) -> bool:
        if not self.token:
            self.last_error = "нужен общий токен"
            return False
        if self.client is not None:
            return True
        try:
            client = mqtt_client.Client(
                mqtt_client.CallbackAPIVersion.VERSION2,
                client_id=f"cp-{self._device_id}",
                protocol=mqtt_client.MQTTv311,
            )
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            self.log(f"Облако: не создать клиента ({exc})")
            return False
        client.on_connect = self._on_connect
        client.on_message = self._on_message
        client.on_disconnect = self._on_disconnect
        client.reconnect_delay_set(3, 60)
        try:
            use_tls, host, port = _parse_broker(self.broker)
            if use_tls:
                client.tls_set()
            client.connect_async(host, port, keepalive=60)
            client.loop_start()
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            self.log(f"Облако: не подключиться ({exc})")
            return False
        self.client = client
        self._stop.clear()
        self._presence_thread = threading.Thread(
            target=self._presence_loop, daemon=True, name="cloud-presence"
        )
        self._presence_thread.start()
        self.log(f"Облако: подключаюсь к {self.broker}")
        return True

    def stop(self) -> None:
        self._stop.set()
        client = self.client
        self.client = None
        if client is None:
            return
        try:
            if self.connected:
                client.publish(self._presence_topic(), b"", qos=1, retain=True)
            client.disconnect()
            client.loop_stop()
        except Exception:
            pass
        self.connected = False

    def _presence_loop(self) -> None:
        while not self._stop.wait(PRESENCE_EVERY):
            try:
                self._publish_presence()
                self._publish_pending()
            except Exception as exc:  # noqa: BLE001
                self.log(f"Облако: ошибка фоновой отправки ({exc})")

    # ------------------------------------------------------------- подключение

    def _on_connect(self, client, _userdata, _flags, reason, _properties=None) -> None:
        if int(getattr(reason, "value", reason) or 0) != 0:
            self.connected = False
            self.last_error = str(reason)
            self.log(f"Облако: брокер отказал ({reason})")
            return
        self.connected = True
        self.last_connected_at = time.time()
        self.last_error = ""
        try:
            client.subscribe(
                [(self.topic_data, 1), (self.topic_presence_sub, 1), (self.topic_request, 1)]
            )
        except Exception as exc:  # noqa: BLE001
            self.log(f"Облако: не подписаться ({exc})")
        with self._published_lock:
            self._published.clear()
        self._publish_presence()
        self._publish_pending()
        self._request_sync()
        self.log("Облако: подключено")

    def _on_disconnect(self, _client, _userdata, _flags, reason, _properties=None) -> None:
        self.connected = False
        self.last_error = str(reason) if reason else "нет связи"
        self.log(f"Облако: отключено ({reason})")

    # --------------------------------------------------------------- публикация

    def _presence_topic(self) -> str:
        return f"{self.topic_presence}/{self._device_id}"

    def _publish_presence(self) -> None:
        client = self.client
        if not client or not self.connected:
            return
        payload = {
            "id": self._device_id,
            "name": self.peer_name,
            "url": self.advertise_url,
            "ts": time.time(),
            "version": 2,
            "role": self.role,
        }
        try:
            state = self.state_provider() or {}
        except Exception as exc:  # noqa: BLE001
            self.log(f"Облако: не собрать состояние цен ({exc})")
            state = {}
        prices = {
            key: state[key]
            for key in ("at", "by", "plan_at", "plan_by", "seed", "can_parse", "watch")
            if state.get(key)
        }
        if prices:
            payload["prices"] = prices
        client.publish(self._presence_topic(), seal(self._key, payload), qos=1, retain=True)

    def _request_sync(self) -> None:
        client = self.client
        if not client or not self.connected:
            return
        payload = {"id": self._device_id, "name": self.peer_name, "ts": time.time()}
        client.publish(self.topic_request, json.dumps(payload).encode("utf-8"), qos=1)

    def publish_snapshots(self, snapshots: Sequence[Snapshot], force: bool = False) -> int:
        """Отправить в облако снимки; force — даже если уже отправляли (ответ на запрос)."""
        client = self.client
        if not client or not self.connected or not self._key:
            return 0
        fresh: list[Snapshot] = []
        with self._published_lock:
            for snapshot in snapshots:
                snapshot_id = snapshot.ensure_id()
                if force or snapshot_id not in self._published:
                    fresh.append(snapshot)
                    self._published.add(snapshot_id)
        sent = 0
        for start in range(0, len(fresh), MAX_BATCH):
            batch = fresh[start : start + MAX_BATCH]
            payload = {
                "from": self._device_id,
                "name": self.peer_name,
                "snapshots": [item.to_json() for item in batch],
            }
            try:
                client.publish(self.topic_data, seal(self._key, payload), qos=1)
                sent += len(batch)
            except Exception as exc:  # noqa: BLE001
                self.log(f"Облако: не отправить ({exc})")
                break
        return sent

    def _publish_pending(self, force: bool = False) -> None:
        try:
            snapshots = list(self.snapshot_provider())
        except Exception as exc:  # noqa: BLE001
            self.log(f"Облако: не собрать снимки ({exc})")
            return
        if snapshots:
            self.publish_snapshots(snapshots[-160:], force=force)

    # ------------------------------------------------------------------ приём

    def _on_message(self, _client, _userdata, message) -> None:
        try:
            if message.topic == self.topic_request:
                self._handle_request(message.payload)
                return
            if message.topic.startswith(self.topic_presence + "/"):
                if len(message.payload) < 13:
                    # узел корректно попрощался: пустой retained-пакет
                    peer_id = message.topic.rsplit("/", 1)[-1]
                    with self._peers_lock:
                        self._peers.pop(peer_id, None)
                    return
                self._handle_presence(message.payload)
                return
            if message.topic == self.topic_data:
                self._handle_data(message.payload)
        except Exception as exc:  # noqa: BLE001 — облако не должно ронять приложение
            self.log(f"Облако: пропущено сообщение ({exc})")

    def _handle_presence(self, payload: bytes) -> None:
        data = open_sealed(self._key, payload)
        peer_id = str(data.get("id", ""))
        if not peer_id or peer_id == self._device_id:
            return
        peer_name = str(data.get("name") or "")
        if peer_name == self.peer_name:
            # наш же retained-пакет от прошлого запуска
            return
        try:
            seen_at = float(data.get("ts") or 0.0)
        except (TypeError, ValueError):
            seen_at = 0.0
        seen_at = seen_at or time.time()
        if time.time() - seen_at > 3600:
            # старый retained-пакет от давно закрытого процесса: убираем из брокера
            client = self.client
            if client is not None:
                try:
                    client.publish(
                        f"{self.topic_presence}/{peer_id}", b"", qos=1, retain=True
                    )
                except Exception:
                    pass
            return
        peer = CloudPeer(
            id=peer_id,
            name=peer_name or "устройство",
            url=str(data.get("url") or ""),
            # берём время публикации: retained-пакеты «мёртвых» узлов не вечны
            seen_at=seen_at,
            role=str(data.get("role") or ""),
            prices=dict(data.get("prices") or {}),
        )
        with self._peers_lock:
            # один узел = одно имя: старые retained-пакеты того же устройства не копим
            for other_id, other in list(self._peers.items()):
                if other_id != peer_id and other.name == peer.name:
                    self._peers.pop(other_id, None)
            self._peers[peer_id] = peer
        self.on_presence(peer)

    def _handle_data(self, payload: bytes) -> None:
        data = open_sealed(self._key, payload)
        if str(data.get("from", "")) == self._device_id:
            return
        items = data.get("snapshots") or []
        snapshots: list[Snapshot] = []
        for item in items:
            try:
                snapshots.append(Snapshot.from_json(item))
            except Exception:
                continue
        if not snapshots:
            return
        with self._published_lock:
            for snapshot in snapshots:
                self._published.add(snapshot.ensure_id())
        name = str(data.get("name") or "облако")
        self.on_snapshots(snapshots, name)

    def _handle_request(self, payload: bytes) -> None:
        try:
            data = json.loads(payload.decode("utf-8"))
        except Exception:
            return
        if data.get("id") == self._device_id:
            return
        if str(data.get("kind") or "") == "parse":
            # «Обновить цены» нажали на телефоне: парсит компьютер
            self.on_parse_request(str(data.get("name") or "устройство"))
            return
        now = time.time()
        if now - self._last_request_reply < 20:
            return
        self._last_request_reply = now
        self._publish_pending(force=True)

    def request_parse(self) -> bool:
        """Попросить компьютер в сети спарсить страницу прямо сейчас."""
        client = self.client
        if not client or not self.connected:
            return False
        payload = {
            "id": self._device_id,
            "name": self.peer_name,
            "ts": time.time(),
            "kind": "parse",
        }
        try:
            client.publish(self.topic_request, json.dumps(payload).encode("utf-8"), qos=1)
        except Exception as exc:  # noqa: BLE001
            self.log(f"Облако: не отправить просьбу обновить цены ({exc})")
            return False
        return True

    # ------------------------------------------------------------------ статус

    def peers(self) -> list[CloudPeer]:
        with self._peers_lock:
            return [peer for peer in self._peers.values() if peer.online]

    def peer_count(self) -> int:
        return len(self.peers())

    def announce(self) -> None:
        """Только представиться: кнопка «Найти» не тянет данные."""
        if self.connected:
            self._publish_presence()

    def request_now(self) -> None:
        """Ручная синхронизация: попросить свежее и сразу отдать своё последнее."""
        if not self.connected:
            return
        self._request_sync()
        self._publish_presence()
        try:
            recent = list(self.snapshot_provider())[-4:]
        except Exception as exc:  # noqa: BLE001
            self.log(f"Облако: не собрать снимки ({exc})")
            return
        if recent:
            # даже уже отправленные: устройства должны увидеть сам факт обмена
            self.publish_snapshots(recent, force=True)

    def status(self) -> str:
        if not self.token:
            return "выключено (нужен общий токен)"
        if self.connected:
            return f"подключено · узлов {self.peer_count()}"
        if self.last_error:
            return f"нет связи: {self.last_error}"
        return "подключается…"


def _parse_broker(value: str) -> tuple[bool, str, int]:
    raw = value.strip()
    if "://" not in raw:
        raw = "ssl://" + raw if raw.endswith(":8883") or ":" not in raw else "tcp://" + raw
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "ssl").lower()
    use_tls = scheme in {"ssl", "tls", "mqtts", "https"}
    host = parsed.hostname or "broker.hivemq.com"
    port = parsed.port or (8883 if use_tls else 1883)
    return use_tls, host, port
