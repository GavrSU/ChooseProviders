from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Sequence

from ..config import AppConfig
from ..fetch import Fetcher
from ..models import Snapshot, utcnow
from ..store import Store
from . import schedule
from .cloud import CloudPeer, CloudRelay, room_for
from .direct import DirectTransport, PeerServer, _normalize
from .discovery import Discovery
from .folder import FolderTransport
from .netutil import is_loopback_url, local_url

LogFn = Callable[[str], None]
ONLINE_AFTER = timedelta(minutes=10)


class SyncService:
    def __init__(
        self,
        store: Store,
        config: AppConfig,
        log: LogFn | None = None,
        on_activity: Callable[[str], None] | None = None,
    ):
        self.store = store
        self.config = config
        self.log = log or (lambda _: None)
        self.on_activity = on_activity or (lambda _note: None)
        self._lock = threading.RLock()
        self.discovery: Discovery | None = None
        self.cloud: CloudRelay | None = None
        self.server = PeerServer(
            host=config.server_host,
            port=config.server_port,
            token=config.server_token,
            peer_name=config.peer_name,
            snapshot_provider=self._snapshots_for_peer,
            on_receive=self._receive,
            log=self.log,
            on_peer=self._record_peer,
            network_provider=self._network_info,
            on_parse_request=self._parse_requested,
        )

        # «кто спарсил и когда» и «кто спарсит следующий» — общее состояние сети
        self._price: dict = self._load_meta("price_check")
        self._plan: dict = self._load_meta("price_plan")
        self._plan_seen = time.monotonic()
        self._state_lock = threading.RLock()
        self._parse_lock = threading.Lock()
        self._parsing = False
        self._last_parse_start = 0.0
        self._schedule_stop = threading.Event()
        self._schedule_thread: threading.Thread | None = None

    # --------------------------------------------------------------- активность

    def touch(self, note: str = "") -> None:
        """Зафиксировать реальный обмен данными: UI показывает «синхронизация …»."""
        self.config.last_sync_at = utcnow().isoformat()
        # сохранением на диск занимается UI (дебаунс), чтобы фоновые пакеты
        # не переписывали конфиг на каждый снимок
        try:
            self.on_activity(note)
        except Exception as exc:  # noqa: BLE001 — UI не должен ронять синхронизацию
            self.log(f"UI: {exc}")

    def last_sync_at(self) -> datetime | None:
        raw = (self.config.last_sync_at or "").strip()
        if not raw:
            return None
        try:
            moment = datetime.fromisoformat(raw)
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment

    # ----------------------------------------------------- цены: кто и когда

    def _load_meta(self, key: str) -> dict:
        try:
            raw = self.store.get_meta(key)
        except Exception:  # noqa: BLE001
            return {}
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def _save_meta(self, key: str, value: dict) -> None:
        try:
            self.store.set_meta(key, json.dumps(value, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001
            self.log(f"Не сохранить состояние цен ({exc})")

    def _room(self) -> str:
        token = (self.config.server_token or "").strip()
        return room_for(token) if token else "local"

    def _seed(self) -> str:
        """Канонический ключ текущей проверки — одинаковый на ПК и телефоне."""
        at = str((self._price or {}).get("at") or "")
        return schedule.seed_key(at) if at else "start"

    def price_state(self) -> dict:
        """Общая для сети сводка: когда проверяли цены и кто проверит снова."""
        with self._state_lock:
            price = self._price if isinstance(self._price, dict) else {}
            plan = self._plan if isinstance(self._plan, dict) else {}
            return {
                "at": price.get("at") or "",
                "by": price.get("by") or "",
                "plan_at": plan.get("at") or "",
                "plan_by": plan.get("by") or "",
                "plan_owner": plan.get("owner") or "",
                "seed": plan.get("seed") or "",
                "can_parse": True,
            }

    def _presence_state(self) -> dict:
        """В облако отдаём свой план; чужой не переиздаём, чтобы он не жил вечно."""
        state = self.price_state()
        owner = state.get("plan_owner") or ""
        if owner and owner != self.config.peer_name:
            for key in ("plan_at", "plan_by", "plan_owner", "seed"):
                state.pop(key, None)
        # телефон-парсер берёт список моделей из сети
        watch = [str(url).strip() for url in self.config.watchlist if str(url).strip()]
        if watch:
            state["watch"] = watch
        return state

    def _merge_price(self, data: dict, source: str = "") -> bool:
        """Принять более свежую проверку цен от другого узла."""
        with self._state_lock:
            incoming = schedule.parse_iso(str(data.get("at") or ""))
            by = str(data.get("by") or "").strip()
            if incoming is None or not by:
                return False
            if incoming > utcnow() + timedelta(minutes=5):
                return False
            local = schedule.parse_iso(str((self._price or {}).get("at") or ""))
            changed = local is None or incoming > local
            if changed:
                self._price = {"at": schedule.iso(incoming), "by": by}
                self._save_meta("price_check", self._price)
                self._save_meta("price_plan", {})
                self._plan = {}
                self._plan_seen = time.monotonic()
            self._merge_plan(data)
            if changed:
                note = f"цены обновил {by}" + (f" ({source})" if source else "")
                self.log(note)
                self.on_activity(note)
            return changed

    def _merge_plan(self, data: dict) -> None:
        with self._state_lock:
            plan_at = schedule.parse_iso(str(data.get("plan_at") or ""))
            by = str(data.get("plan_by") or "").strip()
            seed = str(data.get("seed") or "")
            if plan_at is None or not by:
                return
            if by not in self._capable_names():
                # план от узла, который не умеет парсить или уже не в сети
                return
            local_seed = self._seed()
            if seed and schedule.seed_key(seed) != local_seed:
                return
            if plan_at < utcnow() - timedelta(minutes=5) or plan_at > utcnow() + timedelta(
                seconds=schedule.HORIZON
            ):
                return
            incoming = {
                "at": schedule.iso(plan_at),
                "owner": by,
                "by": by,
                "seed": local_seed,
            }
            if schedule.plan_is_better(incoming, self._plan, self._room(), local_seed):
                self._plan = incoming
                self._save_meta("price_plan", incoming)
                self._plan_seen = time.monotonic()
                self.on_activity("план обновления цен")

    def _capable_names(self) -> list[str]:
        """Кто умеет парсить: этот компьютер и узлы, объявившие такую возможность."""
        names = {self.config.peer_name}
        if self.cloud is not None:
            for peer in self.cloud.peers():
                if peer.name == self.config.peer_name:
                    continue
                can_parse = bool((peer.prices or {}).get("can_parse"))
                if peer.role == "desktop" or can_parse:
                    names.add(peer.name)
        return sorted(names)

    def _set_plan(self, at: datetime, seed: str, owner: str) -> None:
        with self._state_lock:
            plan = {
                "at": schedule.iso(at),
                "owner": owner,
                "by": owner,
                "seed": seed,
            }
            self._plan = plan
            self._plan_seen = time.monotonic()
            self._save_meta("price_plan", plan)
        if self.cloud is not None:
            self.cloud.announce()
        self.on_activity("план обновления цен")

    def _drop_plan(self) -> None:
        with self._state_lock:
            if not self._plan:
                return
            self._plan = {}
            self._save_meta("price_plan", {})
            self._plan_seen = time.monotonic()

    def _schedule_once(self) -> None:
        """Один тик планировщика: объявить план или выполнить уже объявленный."""
        with self._state_lock:
            if self._parsing or not self.config.watchlist:
                return
            now = utcnow()
            seed = self._seed()
            names = self._capable_names()
            top = schedule.top_name(self._room(), seed, names)
            plan = self._plan if isinstance(self._plan, dict) else {}
            at = schedule.parse_iso(str(plan.get("at") or ""))
            owner = str(plan.get("owner") or "")
            valid = bool(
                at is not None
                and owner in names
                and schedule.seed_key(str(plan.get("seed") or "")) == seed
                and now - timedelta(minutes=5) <= at <= now + timedelta(seconds=schedule.HORIZON)
            )
            if plan and not valid:
                self._drop_plan()
                plan = {}
            if valid and at is not None:
                self._plan_seen = time.monotonic()
                if owner == self.config.peer_name:
                    if now >= at:
                        self._start_parse("по плану")
                    return
                if now >= at + timedelta(seconds=schedule.LATE_AFTER):
                    others = [name for name in names if name != owner]
                    fallback = schedule.top_name(self._room(), seed, others)
                    if fallback == self.config.peer_name:
                        # владелец не успел — парсим сами, примерно в то же время
                        self._set_plan(now + timedelta(seconds=5), seed, self.config.peer_name)
                        self._start_parse("план просрочен")
                    return
                return
            if top == self.config.peer_name:
                if not self._price:
                    target = now + timedelta(seconds=5)
                else:
                    check_at = schedule.parse_iso(seed) or now
                    target = schedule.next_at(check_at, self._room(), seed, now)
                self._set_plan(target, seed, self.config.peer_name)
                return
            if time.monotonic() - self._plan_seen > schedule.GRACE_AFTER:
                # старший узел молчит: подхватываем, чтобы цены не замерли
                self._set_plan(now + timedelta(seconds=5), seed, self.config.peer_name)

    def _start_parse(self, reason: str) -> None:
        now = time.monotonic()
        if now - self._last_parse_start < 20:
            return
        with self._parse_lock:
            if self._parsing:
                return
            self._parsing = True
            self._last_parse_start = now
        threading.Thread(
            target=self._parse_job, args=(reason,), daemon=True, name="price-parse"
        ).start()

    def _parse_job(self, reason: str) -> None:
        ok = False
        try:
            if not self.config.watchlist:
                return
            self.log(f"Цены: проверяю сайт ({reason})")
            stats = self.parse_all(force=True)
            ok = stats.get("checked", 0) > 0
            if not ok:
                self.log("Цены: проверить не удалось — повтор через 2 мин")
        except Exception as exc:  # noqa: BLE001
            self.log(f"Цены: ошибка обновления ({exc})")
        finally:
            with self._parse_lock:
                self._parsing = False
        if ok or self._schedule_stop.is_set():
            return
        seed = self._seed()
        self._set_plan(utcnow() + timedelta(minutes=2), seed, self.config.peer_name)

    def _parse_requested(self, name: str) -> None:
        """Кто-то нажал «Обновить цены»: парсим, если умеем."""
        reason = f"запрос от {name}" if name else "запрос из сети"
        self.log(f"Цены: {reason}")
        self._start_parse(reason)

    def mark_price_check(self, by: str | None = None) -> None:
        """Страница реально проверена: это время показывают все устройства."""
        now = utcnow()
        with self._state_lock:
            self._price = {"at": schedule.iso(now), "by": by or self.config.peer_name}
            self._save_meta("price_check", self._price)
            self._plan = {}
            self._save_meta("price_plan", {})
            self._plan_seen = time.monotonic()
        if self.cloud is not None:
            self.cloud.announce()
        self.on_activity("цены проверены")
        self._schedule_once()

    # --------------------------------------------------------------- планировщик

    def start_scheduler(self) -> None:
        if self._schedule_thread is not None:
            return
        self._schedule_stop.clear()
        self._schedule_thread = threading.Thread(
            target=self._schedule_loop, daemon=True, name="price-plan"
        )
        self._schedule_thread.start()

    def stop_scheduler(self) -> None:
        self._schedule_stop.set()
        self._schedule_thread = None

    def _schedule_loop(self) -> None:
        # даём облаку подключиться и получить retained-планы других узлов
        if self._schedule_stop.wait(4):
            return
        while not self._schedule_stop.wait(5):
            try:
                self._schedule_once()
            except Exception as exc:  # noqa: BLE001
                self.log(f"План цен: {exc}")

    # ------------------------------------------------------------------ адрес

    def advertise_url(self) -> str:
        """Как это устройство видят другие: ручной адрес или локальный IP."""
        manual = (self.config.advertise_url or "").strip()
        if manual:
            return _normalize(manual)
        if not self.config.server_enabled:
            return ""
        return local_url(self.config.server_port)

    # ---------------------------------------------------------------- transports

    def transports(self) -> list:
        items: list = []
        if self.config.shared_folder:
            folder = FolderTransport(self.config.shared_folder, log=self.log)
            if folder.available:
                items.append(folder)
            else:
                self.log(f"Папка синхронизации не найдена: {self.config.shared_folder}")
        if self.config.peers:
            items.append(
                DirectTransport(
                    self.config.peers,
                    self.config.server_token,
                    log=self.log,
                    peer_name=self.config.peer_name,
                    advertise_url=self.advertise_url(),
                )
            )
        return items

    # ------------------------------------------------------------ контакты и peers

    def _record_peer(self, name: str, address: str, url: str = "") -> None:
        """К нам обратился доверенный клиент: запоминаем и, если можно, добавляем."""
        name = (name or "").strip()
        if not name or name == self.config.peer_name:
            return
        if url:
            self._auto_add_peer(name, url, "входящее")
        else:
            self.store.record_peer(name, address, source="входящее")

    def _auto_add_peer(self, name: str, url: str, source: str) -> bool:
        """Добавить найденное устройство в конфиг, чтобы дальше пинговать его самим."""
        name = (name or "").strip()
        if name == self.config.peer_name:
            return False
        url = _normalize(url or "")
        if not url.startswith(("http://", "https://")):
            return False
        if is_loopback_url(url):
            return False
        own = self.advertise_url()
        if own and _normalize(own) == url:
            return False
        with self._lock:
            known = {_normalize(item) for item in self.config.peers}
            if url not in known:
                self.config.peers.append(url)
                self.config.save()
                self.log(f"Найдено устройство: {name or url} → {url}")
            self.store.record_peer(name, url, source=source)
        return True

    def _network_info(self) -> dict:
        """Список известных узлов — им делятся телефоны и компьютеры (gossip)."""
        rows = self.store.peers()
        by_address = {
            _normalize(row.get("address") or ""): row for row in rows if row.get("address")
        }
        now = utcnow()
        cloud_peers = self.cloud.peers() if self.cloud is not None else []
        cloud_by_url = {
            _normalize(peer.url): peer for peer in cloud_peers if peer.url
        }
        peers: list[dict] = []
        shown: set[str] = set()
        shown_urls: set[str] = set()
        for address in list(self.config.peers):
            row = by_address.get(_normalize(address))
            cloud = cloud_by_url.get(_normalize(address))
            name = (row or {}).get("name") or (cloud.name if cloud else "") or address
            if name == self.config.peer_name:
                continue
            last = row.get("last_seen") if row else None
            peers.append(
                {
                    "name": name,
                    "address": address,
                    "url": address,
                    "online": bool(last and now - last <= ONLINE_AFTER) or cloud is not None,
                    "last_sync": last.isoformat() if last else "",
                    "cloud": cloud is not None,
                }
            )
            shown.add(name.strip().lower())
            shown_urls.add(_normalize(address))
        for peer in cloud_peers:
            if peer.name == self.config.peer_name:
                continue
            if peer.name.strip().lower() in shown or _normalize(peer.url) in shown_urls:
                continue
            peers.append(
                {
                    "name": peer.name,
                    "address": "облако",
                    "url": peer.url,
                    "online": True,
                    "last_sync": "",
                    "cloud": True,
                }
            )
            shown.add(peer.name.strip().lower())
            shown_urls.add(_normalize(peer.url))
        return {
            "interval": 30,
            "peers": peers,
            "snapshots": len(self.store.snapshots_since(now - timedelta(days=1))),
            "prices": self.price_state(),
            "watchlist": [str(url) for url in self.config.watchlist if str(url).strip()],
        }

    def network_info(self) -> dict:
        """Публичная сводка сети для UI и gossip-эндпоинта."""
        return self._network_info()

    # --------------------------------------------------------------- автопоиск

    def start_background(self) -> None:
        """UDP-автопоиск в локальной сети + облако по общему токену + план цен."""
        self.start_discovery()
        self.start_cloud()
        self.start_scheduler()

    def stop_background(self) -> None:
        self.stop_scheduler()
        self.stop_discovery()
        self.stop_cloud()

    def start_discovery(self) -> None:
        if self.discovery is not None or not self.config.server_enabled:
            return
        self.discovery = Discovery(
            peer_name=self.config.peer_name,
            port=self.config.server_port,
            token=self.config.server_token,
            advertise_url=self.advertise_url(),
            on_peer=self._auto_add_peer,
            log=self.log,
        )
        self.discovery.start()

    def stop_discovery(self) -> None:
        if self.discovery is not None:
            self.discovery.stop()
            self.discovery = None

    def scan_now(self) -> None:
        if self.discovery is not None:
            self.discovery.announce()
            self.discovery.scan()

    def start_cloud(self) -> None:
        if not self.config.cloud_enabled or not self.config.server_token:
            return
        if self.cloud is not None:
            return
        self.cloud = CloudRelay(
            token=self.config.server_token,
            peer_name=self.config.peer_name,
            broker=self.config.cloud_broker,
            log=self.log,
            on_snapshots=self._cloud_receive,
            on_presence=self._cloud_presence,
            snapshot_provider=self._cloud_snapshots,
            advertise_url=self.advertise_url(),
            role="desktop",
            state_provider=self._presence_state,
            on_parse_request=self._parse_requested,
        )
        self.cloud.start()

    def stop_cloud(self) -> None:
        if self.cloud is not None:
            self.cloud.stop()
            self.cloud = None

    def cloud_status(self) -> str:
        if self.cloud is not None:
            return self.cloud.status()
        if not self.config.server_token:
            return "нужен общий токен"
        if not self.config.cloud_enabled:
            return "выключено"
        return "не запущено"

    def _cloud_snapshots(self) -> list[Snapshot]:
        cutoff = utcnow() - timedelta(days=7)
        return self.store.snapshots_since(cutoff)[-160:]

    def _cloud_receive(self, snapshots: list[Snapshot], name: str) -> int:
        new_count = self.merge(snapshots, origin="облако")
        if name and name != self.config.peer_name:
            self.store.record_peer(name, "облако", source="облако")
        self.log(f"Облако: данные от {name}, новых {new_count}")
        self.touch(f"облако: {name}")
        return new_count

    def _cloud_presence(self, peer: CloudPeer) -> None:
        self.store.record_peer(peer.name, "облако", source="облако")
        if peer.url:
            self._replace_known_url(peer.name, peer.url)
            self._auto_add_peer(peer.name, peer.url, "облако")
        if peer.prices:
            prices = dict(peer.prices)
            plan_by = str(prices.get("plan_by") or "").strip()
            if plan_by and plan_by.casefold() != peer.name.strip().casefold():
                # чужой план не переиздаём: его должен объявить сам владелец
                for key in ("plan_at", "plan_by", "seed"):
                    prices.pop(key, None)
            self._merge_price(prices, source="облако")

    def _replace_known_url(self, name: str, url: str) -> None:
        """Устройство сменило адрес (мобильная сеть) — заменяем старый, не копим."""
        name = (name or "").strip()
        url = _normalize(url or "")
        if not name or not url:
            return
        rows = {row["name"].strip(): row for row in self.store.peers() if row.get("name")}
        row = rows.get(name)
        if not row:
            return
        previous = _normalize(row.get("address") or "")
        if not previous or previous == url:
            return
        with self._lock:
            if previous in self.config.peers:
                self.config.peers[self.config.peers.index(previous)] = url
                self.config.save()

    # ------------------------------------------------------------------ probes

    def check_peers(self, log=None) -> dict[str, bool]:
        """Пинг настроенных пиров: кто сейчас включён. Успех сразу пишем в историю."""
        self.scan_now()
        if self.cloud is not None:
            self.cloud.announce()
        if not self.config.peers:
            return {}
        transport = DirectTransport(
            self.config.peers,
            self.config.server_token,
            log=log or self.log,
            timeout=3.0,
            peer_name=self.config.peer_name,
            advertise_url=self.advertise_url(),
        )
        results = transport.ping_all()
        online: dict[str, bool] = {}
        for address, name in results.items():
            online[address] = bool(name)
            if name:
                self.store.record_peer(name, address, source="прямое")
        return online

    def _snapshots_for_peer(self, since=None) -> list[Snapshot]:
        cutoff = since or (utcnow() - timedelta(days=max(1, self.config.history_days)))
        return self.store.snapshots_since(cutoff)

    def _receive(self, snapshots: list[Snapshot]) -> int:
        new_count = self.merge(snapshots, origin="peer")
        self.touch("прямое соединение")
        return new_count

    # -------------------------------------------------------------------- merge

    def merge(self, snapshots: Sequence[Snapshot], origin: str) -> int:
        new_count = 0
        fresh: list[Snapshot] = []
        newest: Snapshot | None = None
        for snapshot in snapshots:
            if not snapshot.model_key or not snapshot.quotes:
                continue
            expected = snapshot.compute_id()
            if snapshot.id and snapshot.id != expected:
                self.log(f"Снимок от {snapshot.author}: хеш не совпал с содержимым, исправлен")
            snapshot.id = expected
            if newest is None or snapshot.fetched_at > newest.fetched_at:
                newest = snapshot
            try:
                status, _ = self.store.add_snapshot(snapshot, origin=origin)
            except Exception as exc:  # noqa: BLE001
                self.log(f"Снимок {snapshot.id or '?'} отклонён: {exc}")
                continue
            if status == "new":
                new_count += 1
                fresh.append(snapshot)
        if newest is not None and (newest.author or "").strip():
            # даже если цены не изменились, время последней проверки должно
            # доехать до всех устройств
            self._merge_price(
                {"at": newest.fetched_at.isoformat(), "by": newest.author},
                source=origin,
            )
        if fresh and self.cloud is not None and origin != "облако":
            try:
                self.cloud.publish_snapshots(fresh)
            except Exception as exc:  # noqa: BLE001
                self.log(f"Облако: не удалось отправить новые снимки ({exc})")
        return new_count

    # --------------------------------------------------------------------- sync

    def pull(self) -> dict[str, int]:
        stats: dict[str, int] = {}
        for transport in self.transports():
            try:
                snapshots = transport.pull()
            except Exception as exc:  # noqa: BLE001
                self.log(f"{transport.name}: ошибка получения ({exc})")
                continue
            new_count = self.merge(snapshots, origin=transport.name)
            for snapshot in snapshots:
                author = (snapshot.author or "").strip()
                if author and author != self.config.peer_name:
                    self.store.record_peer(author, "", source=transport.name)
            stats[transport.name] = new_count
            if snapshots:
                self.log(f"{transport.name}: получено {len(snapshots)}, новых {new_count}")
            self.touch(transport.name)
        return stats

    def push(self) -> dict[str, int]:
        snapshots = self._snapshots_for_peer()
        stats: dict[str, int] = {}
        for transport in self.transports():
            try:
                sent = transport.push(snapshots)
            except Exception as exc:  # noqa: BLE001
                self.log(f"{transport.name}: ошибка отправки ({exc})")
                continue
            if sent:
                stats[transport.name] = sent
                self.log(f"{transport.name}: отправлено {sent}")
        return stats

    def share(self, snapshots: Sequence[Snapshot], log=None) -> int:
        """Только что спарсенные данные — сразу всем: папка, прямые пиры, облако."""
        sender = log or self.log
        fresh = [item for item in snapshots if item is not None]
        if not fresh:
            return 0
        sent = 0
        for transport in self.transports():
            try:
                sent += transport.push(fresh) or 0
            except Exception as exc:  # noqa: BLE001
                sender(f"{transport.name}: не удалось разослать ({exc})")
        if self.cloud is not None:
            try:
                sent += self.cloud.publish_snapshots(fresh)
            except Exception as exc:  # noqa: BLE001
                sender(f"Облако: не удалось разослать ({exc})")
        if sent:
            sender(f"Разослано снимков: {sent}")
            self.touch("разослано")
        return sent

    def sync(self) -> dict[str, int]:
        merged = self.pull()
        pushed = self.push()
        if not merged:
            self.log("Синхронизация: новых данных от других клиентов нет")
        cloud_peer = self.cloud is not None and self.cloud.peer_count() > 0
        if merged or pushed or cloud_peer:
            self.touch("синхронизация")
        return merged

    def parse_all(self, force: bool = False, log=None) -> dict[str, int]:
        """Проверить сайт по всему списку моделей и сразу раздать новые цены."""
        sender = log or self.log
        fetcher = Fetcher(self.store, self.config, sender)
        fetched = 0
        checked = 0
        errors = 0
        parsed: list[Snapshot] = []
        for url in list(self.config.watchlist):
            result = fetcher.fetch(url, force=force, author=self.config.peer_name)
            if result.status == "fetched":
                fetched += 1
            elif result.status == "error":
                errors += 1
                sender(f"Ошибка: {result.message}")
            if result.checked:
                checked += 1
            if result.status == "fetched" and result.snapshot is not None:
                parsed.append(result.snapshot)
        if parsed:
            self.share(parsed, sender)
        if checked:
            # время проверки общее для сети: его показывают и телефон, и ПК
            self.mark_price_check()
        return {"fetched": fetched, "checked": checked, "errors": errors}

    def run(self, force: bool = False) -> dict:
        """Забрать чужое -> спарсить устаревшее -> отдать своё."""
        self.log("Синхронизация: забираем данные у других клиентов")
        if self.cloud is not None:
            self.cloud.request_now()
        pulled = self.pull()

        stats = self.parse_all(force=force)
        pushed = self.push()

        cloud_peer = self.cloud is not None and self.cloud.peer_count() > 0
        if pulled or pushed or cloud_peer or stats.get("checked"):
            self.touch("синхронизация")
        return {"fetched": stats["fetched"], "errors": stats["errors"]}

    # ------------------------------------------------------------------- server

    def start_server(self) -> bool:
        if not self.config.server_enabled:
            return False
        return self.server.start()

    def stop_server(self) -> None:
        self.server.stop()
