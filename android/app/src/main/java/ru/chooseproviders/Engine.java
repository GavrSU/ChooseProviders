package ru.chooseproviders;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.Handler;
import android.os.Looper;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.IOException;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Ядро приложения: HTTP-сервер, фоновые проверки и обмен снимками.
 *
 * Синхронизация идёт сама по расписанию, повторяется при появлении сети/VPN и
 * переживает смену интерфейсов: сервер слушает 0.0.0.0, клиент каждый раз
 * открывает новое соединение.
 */
public final class Engine {
    public interface Listener {
        void onEngineChanged();
    }

    private static final long DAY = 24L * 60 * 60 * 1000;
    private static final long OVERLAP = 5L * 60 * 1000;
    private static final int OUTGOING_LIMIT = 120;
    private static final int REMOTE_LIMIT = 240;

    private static volatile Engine instance;

    private final Context app;
    public final AppState state;
    public final SnapshotCache cache;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService io = Executors.newCachedThreadPool();
    private final ExecutorService syncPool = Executors.newSingleThreadExecutor();
    private final CopyOnWriteArrayList<Listener> listeners = new CopyOnWriteArrayList<>();
    private final AtomicBoolean syncing = new AtomicBoolean();

    private volatile boolean started;
    private volatile long lastSync;
    private volatile String priceAt = "";
    private volatile String priceBy = "";
    private volatile String planAt = "";
    private volatile String planBy = "";
    private volatile String planSeed = "";
    private volatile long planSeenAt;
    private final AtomicBoolean parsing = new AtomicBoolean();
    private final Object parseLock = new Object();
    private volatile long lastParseStart;
    private final ExecutorService parsePool = Executors.newSingleThreadExecutor();
    private volatile String parseNote = "";
    private volatile boolean serverRunning;
    private volatile String serverError = "";
    private volatile boolean networkAvailable;
    private volatile boolean vpn;
    private PeerServer server;
    private Discovery discovery;
    private CloudRelay cloud;
    private final Map<String, CloudPresence> cloudPeers = new ConcurrentHashMap<>();
    private ConnectivityManager connectivity;
    private ConnectivityManager.NetworkCallback networkCallback;

    private static final class CloudPresence {
        final String name;
        final String url;
        final long seen;
        final String role;
        final boolean canParse;
        final List<String> watch;

        CloudPresence(String name, String url, long seen, String role, boolean canParse,
                      List<String> watch) {
            this.name = name;
            this.url = url;
            this.seen = seen;
            this.role = role;
            this.canParse = canParse;
            this.watch = watch;
        }
    }

    private final CloudRelay.Listener cloudListener = new CloudRelay.Listener() {
        @Override
        public void onCloudSnapshots(String name, JSONArray snapshots, String fromId) {
            JSONArray added = cache.mergeReturning(snapshots);
            lastSync = System.currentTimeMillis();
            state.setLastSync(lastSync);
            mergeSnapshotPrices(snapshots);
            notifyChanged();
        }

        @Override
        public void onCloudPresence(String id, String name, String url, long seenAt,
                                    String role, JSONObject prices) {
            boolean canParse = prices != null && prices.optBoolean("can_parse", false);
            List<String> watch = prices == null
                    ? new ArrayList<>() : watchList(prices.optJSONArray("watch"));
            cloudPeers.put(id, new CloudPresence(name, url, seenAt, role, canParse, watch));
            if (url != null && !url.isEmpty()) {
                // адрес из облака может быть недоступен (CGNAT): статус уточнит пинг
                addPeer(name, url, true, false);
            }
            mergePrices(prices, name);
            notifyChanged();
        }

        @Override
        public void onCloudPresenceGone(String id, String name) {
            if (cloudPeers.remove(id) != null) {
                if (!name.isEmpty() && name.equalsIgnoreCase(planBy)) {
                    planAt = "";
                    planBy = "";
                    planSeed = "";
                    state.setPlanState("", "", "");
                }
                notifyChanged();
            }
        }
    };

    private final Runnable ticker = new Runnable() {
        @Override
        public void run() {
            if (!started) {
                return;
            }
            requestSync("по расписанию");
            main.postDelayed(this, Math.max(15, state.interval()) * 1000L);
        }
    };

    /** Раз в 5 секунд: объявить план проверки цен или выполнить уже объявленный. */
    private final Runnable planTicker = new Runnable() {
        @Override
        public void run() {
            if (!started) {
                return;
            }
            try {
                scheduleOnce();
            } catch (Exception exc) {
                android.util.Log.d("CP-Plan", "план цен: " + exc);
            }
            main.postDelayed(this, 5_000L);
        }
    };

    private Engine(Context context) {
        app = context.getApplicationContext();
        state = new AppState(app);
        cache = new SnapshotCache(app.getFilesDir());
        lastSync = state.lastSync();
        priceAt = state.priceAt();
        priceBy = state.priceBy();
        planAt = state.planAt();
        planBy = state.planBy();
        planSeed = state.planSeed();
        planSeenAt = System.currentTimeMillis();
        networkAvailable = Net.hasNetwork(app);
        vpn = Net.vpnActive(app);
    }

    public static Engine get(Context context) {
        Engine local = instance;
        if (local == null) {
            synchronized (Engine.class) {
                local = instance;
                if (local == null) {
                    local = new Engine(context);
                    instance = local;
                }
            }
        }
        return local;
    }

    // ------------------------------------------------------------------ жизненный цикл

    public synchronized void start() {
        if (!started) {
            started = true;
            registerNetwork();
        }
        refreshNetworkState();
        startServer();
        startDiscovery();
        startCloud();
        main.removeCallbacks(ticker);
        main.postDelayed(ticker, 1500);
        main.removeCallbacks(planTicker);
        main.postDelayed(planTicker, 6_000);
        notifyChanged();
    }

    public synchronized void stop() {
        started = false;
        main.removeCallbacks(ticker);
        main.removeCallbacks(planTicker);
        stopServer();
        stopDiscovery();
        stopCloud();
        cloudPeers.clear();
        unregisterNetwork();
        notifyChanged();
    }

    public boolean started() {
        return started;
    }

    // ------------------------------------------------------------------ сервер

    private synchronized void startServer() {
        if (!state.serverEnabled()) {
            stopServer();
            return;
        }
        if (server != null && server.isAlive()) {
            return;
        }
        PeerServer candidate = new PeerServer(state.port(), this);
        try {
            candidate.start(PeerServer.SOCKET_READ_TIMEOUT, false);
            server = candidate;
            serverRunning = true;
            serverError = "";
        } catch (IOException exc) {
            serverRunning = false;
            serverError = "порт " + state.port() + " занят";
            try {
                candidate.stop();
            } catch (Exception ignored) {
                // уже не слушает
            }
        }
        notifyChanged();
    }

    public synchronized void restartServer() {
        stopServer();
        startServer();
    }

    public synchronized void restartDiscovery() {
        stopDiscovery();
        startDiscovery();
    }

    // ------------------------------------------------------------ автопоиск

    private synchronized void startDiscovery() {
        if (discovery != null || !state.serverEnabled() || !started) {
            return;
        }
        String url = advertiseUrl();
        if (url.isEmpty() || Net.isLoopback(url)) {
            return;
        }
        discovery = new Discovery(this, state.name(), state.port(), state.token(), url);
        discovery.start(app);
    }

    private synchronized void stopDiscovery() {
        if (discovery != null) {
            discovery.stop();
            discovery = null;
        }
    }

    /** «Найти»: только обнаружение устройств. Данные обменивает «Синхронизировать». */
    public void discoverNow() {
        if (discovery != null) {
            discovery.scan();
        }
        CloudRelay local = cloud;
        if (local != null) {
            local.announce();
        }
        notifyChanged();
    }

    /** Время самых свежих цен: общая проверка сети, иначе — самый новый снимок. */
    public long latestDataAt() {
        long at = SnapshotCache.parseTime(priceAt);
        return at > 0 ? at : cache.newest();
    }

    /** Кто проверял цены последним (пусто — неизвестно, старые данные). */
    public String latestDataBy() {
        return priceBy == null ? "" : priceBy;
    }

    public String planAt() {
        return planAt == null ? "" : planAt;
    }

    public String planBy() {
        return planBy == null ? "" : planBy;
    }

    /** Телефон правда может проверить цены: включено в настройках и есть что проверять. */
    public boolean canParsePrices() {
        return state.parseEnabled() && !requiredModels().isEmpty();
    }

    /**
     * Модели, которые сейчас нужны сети: свои выбранные + списки всех онлайн-
     * устройств. Модели выключенных компьютеров не тратят запросы.
     */
    public List<String> requiredModels() {
        return new ArrayList<>(requiredModelSources().keySet());
    }

    /** URL -> кто из онлайн-устройств просит эту модель. */
    public LinkedHashMap<String, List<String>> requiredModelSources() {
        LinkedHashMap<String, List<String>> out = new LinkedHashMap<>();
        for (String url : state.watchUrls()) {
            addModelSource(out, url, state.name());
        }
        for (Peer peer : peers()) {
            if (!peer.online) {
                continue;
            }
            for (String url : peer.watch) {
                addModelSource(out, url, peer.label());
            }
        }
        return out;
    }

    private static void addModelSource(Map<String, List<String>> out, String url, String source) {
        String clean = canonicalModelUrl(url);
        if (clean.isEmpty()) {
            return;
        }
        List<String> sources = out.computeIfAbsent(clean, key -> new ArrayList<>());
        if (source != null && !source.isEmpty() && !sources.contains(source)) {
            sources.add(source);
        }
    }

    /** Один и тот же URL без хвостового слэша и с https — одна модель. */
    public static String canonicalModelUrl(String raw) {
        String value = raw == null ? "" : raw.trim();
        if (value.isEmpty()) {
            return "";
        }
        String modelId = RouterAiApi.modelId(value);
        if (!modelId.isEmpty()) {
            return "https://routerai.ru/models/" + modelId;
        }
        return value;
    }

    private static List<String> watchList(JSONArray array) {
        List<String> out = new ArrayList<>();
        if (array == null) {
            return out;
        }
        for (int index = 0; index < array.length(); index++) {
            String url = array.optString(index, "").trim();
            if (!url.isEmpty() && !out.contains(url)) {
                out.add(url);
            }
        }
        return out;
    }

    public boolean parseEnabled() {
        return state.parseEnabled();
    }

    public String parseStatus() {
        return parseNote == null ? "" : parseNote;
    }

    public synchronized JSONObject priceState() {
        JSONObject out = new JSONObject();
        try {
            if (priceAt != null && !priceAt.isEmpty()) {
                out.put("at", priceAt);
                out.put("by", priceBy == null ? "" : priceBy);
            }
            out.put("can_parse", canParsePrices());
            if (planAt != null && !planAt.isEmpty()
                    && planBy != null && !planBy.isEmpty()) {
                out.put("plan_at", planAt);
                out.put("plan_by", planBy);
                out.put("seed", planSeed == null ? "" : planSeed);
            }
        } catch (org.json.JSONException ignored) {
            // поля простые
        }
        return out;
    }

    /** В облако отдаём только свой план: чужой не должен жить вечно. */
    public JSONObject presencePrices() {
        JSONObject out = priceState();
        String owner = out.optString("plan_by", "");
        if (!owner.isEmpty() && !owner.equalsIgnoreCase(state.name())) {
            out.remove("plan_at");
            out.remove("plan_by");
            out.remove("seed");
        }
        // Свои выбранные модели: другие узлы добавят их в общий список проверки,
        // но интерфейс телефона они не изменят.
        List<String> local = state.watchUrls();
        if (!local.isEmpty()) {
            try {
                out.put("watch", new JSONArray(local));
            } catch (org.json.JSONException ignored) {
                // список простой
            }
        }
        return out;
    }

    /** Принять сведения о проверке цен и плане от другого узла. */
    public void mergePrices(JSONObject prices) {
        mergePrices(prices, "");
    }

    public void mergePrices(JSONObject prices, String sourceName) {
        if (prices == null) {
            return;
        }
        boolean changed = false;
        String at = prices.optString("at", "");
        String by = prices.optString("by", "").trim();
        long incoming = SnapshotCache.parseTime(at);
        long local = SnapshotCache.parseTime(priceAt);
        if (incoming > 0 && !by.isEmpty() && incoming > local
                && incoming < System.currentTimeMillis() + 5 * 60 * 1000L) {
            priceAt = at;
            priceBy = by;
            state.setPriceState(priceAt, priceBy);
            // цены проверили заново — старый план больше не актуален
            planAt = "";
            planBy = "";
            planSeed = "";
            state.setPlanState("", "", "");
            planSeenAt = System.currentTimeMillis();
            changed = true;
        }
        long plan = SnapshotCache.parseTime(prices.optString("plan_at", ""));
        String planOwner = prices.optString("plan_by", "").trim();
        String incomingSeed = prices.optString("seed", "");
        long now = System.currentTimeMillis();
        boolean seedOk = incomingSeed.isEmpty()
                || PricePlan.seedKey(incomingSeed).equals(currentSeed());
        boolean ownerOk = sourceName == null || sourceName.trim().isEmpty()
                || planOwner.equalsIgnoreCase(sourceName.trim());
        if (plan > now - 5 * 60 * 1000L
                && plan < now + PricePlan.HORIZON * 1000L
                && !planOwner.isEmpty() && seedOk && ownerOk) {
            long localPlan = SnapshotCache.parseTime(planAt);
            if (localPlan == 0 || Math.abs(plan - localPlan) > 1_000L
                    || !planOwner.equalsIgnoreCase(planBy)) {
                planAt = prices.optString("plan_at", "");
                planBy = planOwner;
                planSeed = incomingSeed.isEmpty()
                        ? currentSeed() : PricePlan.seedKey(incomingSeed);
                state.setPlanState(planAt, planBy, planSeed);
                planSeenAt = now;
                changed = true;
            }
        }
        if (changed) {
            notifyChanged();
        }
    }

    /** Даже без presence: самый новый снимок знает, кто и когда его спарсил. */
    private void mergeSnapshotPrices(JSONArray snapshots) {
        if (snapshots == null) {
            return;
        }
        long best = 0;
        String author = "";
        for (int i = 0; i < snapshots.length(); i++) {
            JSONObject item = snapshots.optJSONObject(i);
            if (item == null) {
                continue;
            }
            long fetched = SnapshotCache.parseTime(item.optString("fetched_at", ""));
            if (fetched > best) {
                best = fetched;
                author = item.optString("author", "");
            }
        }
        if (best > 0 && !author.isEmpty()) {
            JSONObject data = new JSONObject();
            try {
                data.put("at", SnapshotCache.iso(best));
                data.put("by", author);
            } catch (org.json.JSONException ignored) {
                return;
            }
            mergePrices(data);
        }
    }

    /** Есть ли в сети узел, который может проверить цены. */
    public boolean desktopOnline() {
        for (Peer peer : peers()) {
            if (!peer.online) {
                continue;
            }
            if ("desktop".equalsIgnoreCase(peer.version) || peer.canParse) {
                return true;
            }
            if (peer.version.isEmpty() && !peer.cloud) {
                // прямой пир неизвестной версии — скорее всего компьютер
                return true;
            }
        }
        return false;
    }

    /** «Обновить цены»: если телефон умеет парсить — делает это сам, иначе просит сеть. */
    public void requestPriceUpdate() {
        if (canParsePrices()) {
            startParse("кнопка");
            return;
        }
        CloudRelay relay = cloud;
        if (relay != null) {
            relay.requestParse();
        }
        io.execute(() -> {
            for (Peer peer : state.peers()) {
                if (!peer.online || peer.cloud || peer.url.isEmpty()) {
                    continue;
                }
                try {
                    Net.postJson(peer.url + "/v1/parse", state.token(), state.name(),
                            advertiseUrl(), "{}", 6_000);
                } catch (Exception ignored) {
                    // компьютер мог уйти — облако попросит его отдельно
                }
            }
        });
    }

    // ------------------------------------------------------- план проверки цен

    private String room() {
        String token = state.token();
        return token == null || token.trim().isEmpty()
                ? "local" : PricePlan.roomFor(token.trim());
    }

    /** Канонический ключ текущей проверки — одинаковый на ПК и телефоне. */
    private String currentSeed() {
        return priceAt == null || priceAt.isEmpty() ? "start" : PricePlan.seedKey(priceAt);
    }

    private List<String> capableNames() {
        Set<String> names = new HashSet<>();
        if (canParsePrices()) {
            names.add(state.name());
        }
        for (Peer peer : peers()) {
            if (peer.online && (peer.canParse || "desktop".equalsIgnoreCase(peer.version))) {
                names.add(peer.label());
            }
        }
        return new ArrayList<>(names);
    }

    private synchronized void setPlan(long atMs, String seed, String owner) {
        planAt = SnapshotCache.iso(atMs);
        planBy = owner;
        planSeed = seed;
        planSeenAt = System.currentTimeMillis();
        state.setPlanState(planAt, planBy, planSeed);
        CloudRelay relay = cloud;
        if (relay != null) {
            relay.announce();
        }
        notifyChanged();
    }

    private synchronized void dropPlan() {
        if (planAt == null || planAt.isEmpty()) {
            planSeed = "";
            return;
        }
        planAt = "";
        planBy = "";
        planSeed = "";
        state.setPlanState("", "", "");
        notifyChanged();
    }

    /** Один тик: объявить план или выполнить уже объявленный. */
    private synchronized void scheduleOnce() {
        if (parsing.get() || !canParsePrices()) {
            return;
        }
        long now = System.currentTimeMillis();
        String seed = currentSeed();
        String room = room();
        List<String> names = capableNames();
        String top = PricePlan.top(room, seed, names);
        long at = SnapshotCache.parseTime(planAt);
        String owner = planBy == null ? "" : planBy;
        boolean valid = at > 0 && containsName(names, owner)
                && seed.equals(PricePlan.seedKey(planSeed))
                && now - 5 * 60 * 1000L <= at
                && at <= now + PricePlan.HORIZON * 1000L;
        if (!valid && planAt != null && !planAt.isEmpty()) {
            dropPlan();
        }
        if (valid) {
            planSeenAt = now;
            if (owner.equalsIgnoreCase(state.name())) {
                if (now >= at) {
                    startParse("по плану");
                }
                return;
            }
            if (now >= at + PricePlan.LATE_AFTER * 1000L) {
                List<String> others = PricePlan.minus(names, owner);
                String fallback = PricePlan.top(room, seed, others);
                if (fallback != null && fallback.equalsIgnoreCase(state.name())) {
                    // владелец не успел — парсим сами, примерно в то же время
                    setPlan(now + 5_000L, seed, state.name());
                    startParse("план просрочен");
                }
            }
            return;
        }
        if (top != null && top.equalsIgnoreCase(state.name())) {
            long target;
            if (priceAt == null || priceAt.isEmpty()) {
                target = now + 5_000L;
            } else {
                target = PricePlan.nextAt(SnapshotCache.parseTime(seed), room, seed, now);
            }
            setPlan(target, seed, state.name());
            return;
        }
        if (now - planSeenAt > PricePlan.GRACE_AFTER * 1000L) {
            // старший узел молчит: подхватываем, чтобы цены не замерли
            setPlan(now + 5_000L, seed, state.name());
        }
    }

    private static boolean containsName(List<String> names, String name) {
        for (String item : names) {
            if (item.equalsIgnoreCase(name)) {
                return true;
            }
        }
        return false;
    }

    /** Кнопка/просьба из сети: проверить цены прямо сейчас. */
    public void parseNow() {
        if (!state.parseEnabled()) {
            return;
        }
        startParse("кнопка");
    }

    private void startParse(String reason) {
        long now = System.currentTimeMillis();
        synchronized (parseLock) {
            if (parsing.get() || now - lastParseStart < 20_000L) {
                return;
            }
            parsing.set(true);
            lastParseStart = now;
        }
        parsePool.execute(() -> parseJob(reason));
    }

    private void parseJob(String reason) {
        boolean ok = false;
        try {
            List<String> urls = requiredModels();
            if (urls.isEmpty()) {
                parseNote = "нет моделей для проверки";
                return;
            }
            parseNote = "проверяю цены · моделей: " + urls.size() + "…";
            notifyChanged();
            int checked = 0;
            int errors = 0;
            long maxFetched = 0;
            JSONArray parsed = new JSONArray();
            for (String url : urls) {
                try {
                    String html = null;
                    Exception htmlError = null;
                    try {
                        html = Net.getPage(url, 25_000);
                    } catch (Exception exc) {
                        // API может ответить даже если HTML недоступен:
                        // тогда просто не будет скорости.
                        htmlError = exc;
                    }
                    JSONObject snapshot;
                    try {
                        snapshot = RouterAiApi.parse(url, html, state.name());
                    } catch (RouterAiApi.NotChatException exc) {
                        errors++;
                        parseNote = "не чат-модель: " + RouterAiApi.modelId(url);
                        continue;
                    } catch (Exception apiError) {
                        if (html == null) {
                            throw htmlError != null ? htmlError : apiError;
                        }
                        android.util.Log.d("CP-Price",
                                "API: " + apiError + "; цены из HTML");
                        snapshot = PriceParser.parse(html, url, state.name());
                    }
                    checked++;
                    long fetched = SnapshotCache.parseTime(
                            snapshot.optString("fetched_at", ""));
                    if (fetched > maxFetched) {
                        maxFetched = fetched;
                    }
                    parsed.put(snapshot);
                    JSONArray one = new JSONArray();
                    one.put(snapshot);
                    cache.mergeReturning(one);
                } catch (Exception exc) {
                    errors++;
                    parseNote = "ошибка: " + shortError(exc);
                }
            }
            if (checked > 0) {
                long at = maxFetched > 0 ? maxFetched : System.currentTimeMillis();
                priceAt = SnapshotCache.iso(at);
                priceBy = state.name();
                state.setPriceState(priceAt, priceBy);
                planAt = "";
                planBy = "";
                planSeed = "";
                state.setPlanState("", "", "");
                planSeenAt = System.currentTimeMillis();
                parseNote = "цены проверены · " + checked + " из " + urls.size()
                        + (errors > 0 ? " · ошибок " + errors : "");
                ok = true;
            } else {
                parseNote = "не удалось проверить цены"
                        + (errors > 0 ? " · ошибок " + errors : "");
            }
            if (parsed.length() > 0) {
                shareSnapshots(parsed);
            }
            if (checked > 0) {
                CloudRelay relay = cloud;
                if (relay != null) {
                    relay.announce();
                }
            }
        } catch (Exception exc) {
            parseNote = "ошибка: " + shortError(exc);
        } finally {
            parsing.set(false);
            notifyChanged();
        }
        if (ok) {
            scheduleOnce();
        } else if (canParsePrices()) {
            String seed = currentSeed();
            setPlan(System.currentTimeMillis() + 120_000L, seed, state.name());
        }
    }

    /** Только что спарсенные цены — сразу всем: облако и прямые адреса. */
    private void shareSnapshots(JSONArray snapshots) {
        if (snapshots == null || snapshots.length() == 0) {
            return;
        }
        CloudRelay relay = cloud;
        if (relay != null) {
            relay.publishSnapshots(snapshots, false);
        }
        boolean wifi = Net.onWifi(app);
        for (Peer peer : state.peers()) {
            if (peer.cloud || peer.url.isEmpty()) {
                continue;
            }
            if (!wifi && peer.auto && Net.privateLan(peer.url)) {
                // домашний адрес с мобильного интернета не открыть
                continue;
            }
            for (int start = 0; start < snapshots.length(); start += 40) {
                JSONArray batch = new JSONArray();
                int end = Math.min(start + 40, snapshots.length());
                for (int i = start; i < end; i++) {
                    batch.put(snapshots.opt(i));
                }
                JSONObject payload = new JSONObject();
                try {
                    payload.put("snapshots", batch);
                    Net.postJson(peer.url + "/v1/snapshots", state.token(), state.name(),
                            advertiseUrl(), payload.toString(), 8_000);
                } catch (Exception ignored) {
                    // прямой адрес мог смениться — данные уйдут через облако
                }
            }
        }
    }

    /** Настройку включили/выключили: план и присутствие обновляются сразу. */
    public void onParseSettingChanged() {
        if (!canParsePrices() && state.name().equalsIgnoreCase(planBy)) {
            dropPlan();
        }
        CloudRelay relay = cloud;
        if (relay != null) {
            relay.announce();
        }
        if (state.parseEnabled()) {
            planSeenAt = System.currentTimeMillis();
            scheduleOnce();
        }
        notifyChanged();
    }

    // -------------------------------------------------------------- облако

    private synchronized void startCloud() {
        if (cloud != null || !started || !state.cloudEnabled() || state.token().isEmpty()) {
            return;
        }
        cloud = new CloudRelay(this, cloudListener, state.token(), state.name(),
                state.cloudBroker(), advertiseUrl());
        cloud.start();
    }

    public synchronized void restartCloud() {
        stopCloud();
        startCloud();
        notifyChanged();
    }

    private synchronized void stopCloud() {
        if (cloud != null) {
            cloud.stop();
            cloud = null;
        }
    }

    public String cloudStatus() {
        if (state.token().isEmpty()) {
            return "нужен общий токен";
        }
        if (!state.cloudEnabled()) {
            return "выключено";
        }
        CloudRelay local = cloud;
        return local == null ? "запуск…" : local.status();
    }

    public boolean cloudConnected() {
        CloudRelay local = cloud;
        return local != null && local.connected();
    }

    public void requestCloudNow() {
        CloudRelay local = cloud;
        if (local != null) {
            local.requestNow();
            local.refresh(true);
        }
    }

    private synchronized void stopServer() {
        if (server != null) {
            try {
                server.stop();
            } catch (Exception ignored) {
                // останавливаем как есть
            }
            server = null;
        }
        serverRunning = false;
        serverError = "";
    }

    public boolean serverRunning() {
        return serverRunning;
    }

    public String serverError() {
        return serverError;
    }

    // ------------------------------------------------------------------ сеть телефона

    public void refreshNetworkState() {
        boolean available = Net.hasNetwork(app);
        boolean vpnNow = Net.vpnActive(app);
        if (available != networkAvailable || vpnNow != vpn) {
            networkAvailable = available;
            vpn = vpnNow;
            notifyChanged();
        }
    }

    public boolean networkAvailable() {
        return networkAvailable;
    }

    public boolean vpnActive() {
        return vpn;
    }

    public String connectionLabel() {
        return Net.connectionLabel(app);
    }

    public String advertiseUrl() {
        if (!state.serverEnabled()) {
            return "";
        }
        String manual = state.advertise();
        if (!manual.isEmpty()) {
            return Net.normalize(manual);
        }
        String ip = Net.primaryAddress(app);
        return ip.isEmpty() ? "" : "http://" + ip + ":" + state.port();
    }

    private void registerNetwork() {
        if (networkCallback != null) {
            return;
        }
        connectivity = (ConnectivityManager) app.getSystemService(Context.CONNECTIVITY_SERVICE);
        if (connectivity == null) {
            return;
        }
        networkCallback = new ConnectivityManager.NetworkCallback() {
            @Override
            public void onAvailable(Network network) {
                refreshNetworkState();
                // VPN включается/выключается — перезапускаем поиск с новым адресом
                main.postDelayed(() -> {
                    refreshNetworkState();
                    if (started) {
                        restartDiscovery();
                        CloudRelay relay = cloud;
                        if (relay != null) {
                            relay.refresh();
                        }
                        requestSync("сеть появилась");
                    }
                }, 2500);
            }

            @Override
            public void onLost(Network network) {
                refreshNetworkState();
            }

            @Override
            public void onCapabilitiesChanged(Network network, NetworkCapabilities caps) {
                refreshNetworkState();
            }
        };
        try {
            connectivity.registerDefaultNetworkCallback(networkCallback);
        } catch (Exception exc) {
            networkCallback = null;
        }
    }

    private void unregisterNetwork() {
        if (connectivity != null && networkCallback != null) {
            try {
                connectivity.unregisterNetworkCallback(networkCallback);
            } catch (Exception ignored) {
                // уже отписались
            }
            networkCallback = null;
        }
    }

    // ------------------------------------------------------------------ синхронизация

    public long lastSync() {
        return lastSync;
    }

    public boolean isSyncing() {
        return syncing.get();
    }

    private volatile long lastRunAt;
    private volatile long lastRequestAt;

    public void requestSync(String reason) {
        if (syncing.get() || System.currentTimeMillis() - lastRequestAt < 2000) {
            return;
        }
        lastRequestAt = System.currentTimeMillis();
        syncPool.execute(() -> syncBlocking());
    }

    public List<Peer> peers() {
        List<Peer> direct = state.peers();
        Map<String, CloudPresence> cloudNow = new java.util.HashMap<>();
        long now = System.currentTimeMillis();
        for (Map.Entry<String, CloudPresence> entry : cloudPeers.entrySet()) {
            CloudPresence presence = entry.getValue();
            if (now - presence.seen > 3 * 60 * 1000L) {
                cloudPeers.remove(entry.getKey());
                continue;
            }
            cloudNow.put(entry.getKey(), presence);
        }
        Set<String> cloudNames = new HashSet<>();
        for (CloudPresence presence : cloudNow.values()) {
            cloudNames.add(presence.name.toLowerCase(java.util.Locale.ROOT));
        }
        List<Peer> peers = new ArrayList<>();
        Set<String> known = new HashSet<>();
        for (Peer peer : direct) {
            String key = peer.label().toLowerCase(java.util.Locale.ROOT);
            if (!peer.online && cloudNames.contains(key)) {
                // прямой адрес не отвечает, но узел виден через облако
                continue;
            }
            peers.add(peer);
            known.add(key);
        }
        for (Map.Entry<String, CloudPresence> entry : cloudNow.entrySet()) {
            CloudPresence presence = entry.getValue();
            if (known.contains(presence.name.toLowerCase(java.util.Locale.ROOT))) {
                continue;
            }
            Peer peer = new Peer();
            peer.id = "cloud:" + entry.getKey();
            peer.name = presence.name;
            peer.url = "";
            peer.cloud = true;
            peer.online = true;
            peer.version = presence.role == null ? "" : presence.role;
            peer.canParse = presence.canParse;
            peer.watch = new ArrayList<>(presence.watch);
            peer.lastSeen = presence.seen;
            peer.lastSync = presence.seen;
            peers.add(peer);
            known.add(presence.name.toLowerCase(java.util.Locale.ROOT));
        }
        peers.sort(Comparator
                .comparing((Peer peer) -> !peer.online)
                .thenComparing(peer -> peer.label().toLowerCase(java.util.Locale.ROOT)));
        return peers;
    }

    public int onlineCount() {
        int count = 0;
        for (Peer peer : peers()) {
            if (peer.online) {
                count++;
            }
        }
        return count;
    }

    private void syncBlocking() {
        if (!syncing.compareAndSet(false, true)) {
            return;
        }
        long nowAtStart = System.currentTimeMillis();
        if (nowAtStart - lastRunAt < 3000) {
            syncing.set(false);
            return;
        }
        lastRunAt = nowAtStart;
        refreshNetworkState();
        notifyChanged();
        List<Peer> peers = state.peers();
        try {
            if (!peers.isEmpty()) {
                if (!networkAvailable) {
                    for (Peer peer : peers) {
                        peer.online = false;
                        peer.error = "нет сети";
                    }
                } else {
                    boolean wifi = Net.onWifi(app);
                    List<Callable<Void>> tasks = new ArrayList<>();
                    for (Peer peer : peers) {
                        if (!wifi && peer.auto && Net.privateLan(peer.url)) {
                            // домашний адрес с мобильного интернета не открыть:
                            // не ждём таймаут, узел всё равно виден через облако
                            peer.online = false;
                            peer.error = "не в этой сети — через облако";
                            continue;
                        }
                        tasks.add(() -> {
                            syncPeer(peer);
                            return null;
                        });
                    }
                    try {
                        List<Future<Void>> futures = io.invokeAll(tasks, 90, TimeUnit.SECONDS);
                        for (Future<Void> future : futures) {
                            if (future.isCancelled()) {
                                // пир не успел за общий таймаут
                            }
                        }
                    } catch (InterruptedException exc) {
                        Thread.currentThread().interrupt();
                    }
                }
                persistPeers(peers);
            }
            // облако — тоже полноценный обмен, но только если в нём есть узлы
            boolean anyOnline = cloud != null && cloud.connected() && cloud.peers().size() > 0;
            for (Peer peer : peers) {
                anyOnline |= peer.online;
            }
            if (anyOnline) {
                lastSync = System.currentTimeMillis();
                state.setLastSync(lastSync);
            }
        } finally {
            syncing.set(false);
            notifyChanged();
        }
    }

    /** Переносим статусы в актуальный список: за время синхронизации мог добавиться пир. */
    private void persistPeers(List<Peer> updated) {
        List<Peer> current = state.peers();
        for (Peer peer : current) {
            Peer fresh = null;
            for (Peer item : updated) {
                if (item.id.equals(peer.id) || AppState.sameTarget(item.url, peer.url)) {
                    fresh = item;
                    break;
                }
            }
            if (fresh == null) {
                continue;
            }
            peer.name = fresh.name;
            peer.online = fresh.online;
            peer.lastSeen = fresh.lastSeen;
            peer.lastSync = fresh.lastSync;
            peer.lastPush = fresh.lastPush;
            peer.latency = fresh.latency;
            peer.remotePeers = fresh.remotePeers;
            peer.version = fresh.version;
            peer.canParse = fresh.canParse;
            peer.error = fresh.error;
            peer.watch = new ArrayList<>(fresh.watch);
        }
        state.savePeers(current);
    }

    private void syncPeer(Peer peer) {
        try {
            syncPeerOnce(peer);
        } catch (Exception first) {
            try {
                Thread.sleep(600);
            } catch (InterruptedException exc) {
                Thread.currentThread().interrupt();
            }
            try {
                syncPeerOnce(peer);
            } catch (Exception second) {
                peer.online = false;
                peer.error = shortError(second);
            }
        }
    }

    private void syncPeerOnce(Peer peer) throws IOException {
        long started = System.currentTimeMillis();
        JSONObject ping = Net.getJson(
                peer.url + "/v1/ping", state.token(), state.name(), advertiseUrl(), 7_000);
        String remoteName = ping.optString("peer", "");
        if (!remoteName.isEmpty()) {
            peer.name = remoteName;
        }
        peer.online = true;
        peer.lastSeen = started;
        peer.latency = (int) Math.max(1, System.currentTimeMillis() - started);
        peer.error = "";
        peer.version = ping.optString("role", ping.optString("service", ""));
        JSONObject pingPrices = ping.optJSONObject("prices");
        peer.canParse = ping.optBoolean("can_parse", false)
                || (pingPrices != null && pingPrices.optBoolean("can_parse", false));
        JSONArray pingWatch = ping.optJSONArray("watch");
        if (pingWatch == null && pingPrices != null) {
            pingWatch = pingPrices.optJSONArray("watch");
        }
        if (pingWatch != null) {
            peer.watch = watchList(pingWatch);
        }
        mergePrices(pingPrices, peer.name);

        long now = System.currentTimeMillis();
        long since = peer.lastSync > 0 ? peer.lastSync - OVERLAP : now - 30 * DAY;
        String sinceParam = URLEncoder.encode(SnapshotCache.iso(since), StandardCharsets.UTF_8.name());
        JSONObject data = Net.getJson(
                peer.url + "/v1/snapshots?since=" + sinceParam,
                state.token(), state.name(), advertiseUrl(), 25_000);
        JSONArray pulled = cache.mergeReturning(data.optJSONArray("snapshots"));
        if (pulled.length() > 0 && cloud != null) {
            cloud.publishSnapshots(pulled, false);
        }

        long pushSince = peer.lastPush > 0 ? peer.lastPush - OVERLAP : now - 30 * DAY;
        JSONArray outgoing = cache.since(pushSince, OUTGOING_LIMIT);
        if (outgoing.length() > 0) {
            boolean pushed = true;
            int batchSize = 40;
            for (int start = 0; start < outgoing.length(); start += batchSize) {
                JSONArray batch = new JSONArray();
                int end = Math.min(start + batchSize, outgoing.length());
                for (int i = start; i < end; i++) {
                    batch.put(outgoing.opt(i));
                }
                JSONObject payload = new JSONObject();
                try {
                    payload.put("snapshots", batch);
                } catch (org.json.JSONException exc) {
                    break;
                }
                try {
                    Net.postJson(peer.url + "/v1/snapshots", state.token(), state.name(),
                            advertiseUrl(), payload.toString(), 30_000);
                } catch (IOException exc) {
                    pushed = false;
                    break;
                }
            }
            if (pushed) {
                peer.lastPush = now;
            }
        }

        peer.lastSync = now;
        try {
            JSONObject mesh = Net.getJson(
                    peer.url + "/v1/network", state.token(), state.name(), advertiseUrl(), 6_000);
            JSONObject meshPrices = mesh.optJSONObject("prices");
            peer.canParse = mesh.optBoolean("can_parse", peer.canParse)
                    || (meshPrices != null && meshPrices.optBoolean("can_parse", false));
            mergePrices(meshPrices, peer.name);
            JSONArray meshWatch = mesh.optJSONArray("watchlist");
            if (meshWatch != null) {
                peer.watch = watchList(meshWatch);
            }
            JSONArray remote = mesh.optJSONArray("peers");
            peer.remotePeers = remote == null ? 0 : remote.length();
            if (remote != null) {
                for (int i = 0; i < remote.length(); i++) {
                    JSONObject item = remote.optJSONObject(i);
                    if (item == null) {
                        continue;
                    }
                    String url = item.optString("url", "");
                    if (!url.isEmpty()) {
                        addPeer(item.optString("name", ""), url, true);
                    }
                }
            }
        } catch (Exception ignored) {
            // десктоп не обязан знать /v1/network
            peer.remotePeers = 0;
        }
    }

    /** Снимки пришли от другого устройства — сохраняем и сразу отдадим дальше. */
    public int receive(JSONArray items) {
        JSONArray addedItems = cache.mergeReturning(items);
        int added = addedItems.length();
        mergeSnapshotPrices(items);
        // устройство вышло на связь даже без новых цен — это всё равно синхронизация
        lastSync = System.currentTimeMillis();
        state.setLastSync(lastSync);
        CloudRelay relay = cloud;
        if (added > 0 && relay != null) {
            relay.publishSnapshots(addedItems, false);
        }
        notifyChanged();
        return added;
    }

    public void onDiscovered(String name, String url) {
        addPeer(name, url, true);
    }

    /**
     * Добавить найденное или входящее устройство. Автодобавление — только для
     * доверенных источников (токен уже проверен выше).
     */
    public boolean addPeer(String name, String url, boolean auto) {
        return addPeer(name, url, auto, true);
    }

    public boolean addPeer(String name, String url, boolean auto, boolean online) {
        String label = name == null ? "" : name.trim();
        String target = Net.normalize(url);
        if (target.isEmpty() || Net.isLoopback(target)) {
            return false;
        }
        String own = advertiseUrl();
        if (!own.isEmpty() && Net.normalize(own).equalsIgnoreCase(target)) {
            return false;
        }
        if (label.isEmpty()) {
            label = Net.hostLabel(target);
        }
        List<Peer> peers = state.peers();
        long now = System.currentTimeMillis();
        for (Peer peer : peers) {
            if (AppState.sameTarget(peer.url, target)) {
                boolean changed = false;
                if (peer.name.isEmpty() && !label.isEmpty()) {
                    peer.name = label;
                    changed = true;
                }
                if (peer.online != online) {
                    peer.online = online;
                    changed = true;
                }
                peer.lastSeen = now;
                if (changed) {
                    state.savePeers(peers);
                    notifyChanged();
                }
                return true;
            }
        }
        if (auto) {
            // то же имя — тот же узел: не плодим дубли, просто обновляем адрес
            for (Peer peer : peers) {
                if (peer.name.equalsIgnoreCase(label)) {
                    peer.url = target;
                    peer.online = online;
                    peer.lastSeen = now;
                    state.savePeers(peers);
                    notifyChanged();
                    return true;
                }
            }
        }
        Peer peer = Peer.create(label, target);
        peer.auto = auto;
        peer.online = online;
        peer.lastSeen = now;
        peers.add(peer);
        state.savePeers(peers);
        notifyChanged();
        return true;
    }

    /** Устройство само постучалось: запомним, откуда оно, чтобы пинговать обратно. */
    public void rememberIncoming(String name, String peerUrl, String remoteIp) {
        String label = name == null ? "" : name.trim();
        if (label.isEmpty() || label.equals(state.name())) {
            return;
        }
        String url = Net.normalize(peerUrl);
        if (url.isEmpty() || Net.isLoopback(url)) {
            String ip = remoteIp == null ? "" : remoteIp.trim();
            if (!ip.isEmpty() && !ip.startsWith("127.") && !"::1".equals(ip)) {
                // чужой порт неизвестен: у десктопа по умолчанию 8787
                url = "http://" + ip + ":8787";
            }
        }
        addPeer(label, url, true);
    }

    public boolean isKnownUrl(String url) {
        for (Peer peer : state.peers()) {
            if (AppState.sameTarget(peer.url, url)) {
                return true;
            }
        }
        return false;
    }

    // ------------------------------------------------------------------ слушатели

    public void addListener(Listener listener) {
        if (listener != null && !listeners.contains(listener)) {
            listeners.add(listener);
        }
    }

    public void removeListener(Listener listener) {
        listeners.remove(listener);
    }

    public void notifyChanged() {
        main.post(() -> {
            for (Listener listener : listeners) {
                try {
                    listener.onEngineChanged();
                } catch (Exception ignored) {
                    // один сломанный экран не должен ронять остальные
                }
            }
        });
    }

    public String statusLine() {
        int online = onlineCount();
        int total = state.peers().size();
        String sync = lastSync > 0 ? Format.age(lastSync) : "ещё не было";
        return "В сети " + online + " из " + total + " · синхронизация " + sync;
    }

    public String shortError(Throwable exc) {
        if (exc instanceof java.net.ConnectException) {
            return "нет соединения — устройство недоступно";
        }
        if (exc instanceof java.net.SocketTimeoutException) {
            return "таймаут — устройство не ответило";
        }
        if (exc instanceof java.net.UnknownHostException) {
            return "адрес не найден — проверьте DNS/VPN";
        }
        if (exc instanceof javax.net.ssl.SSLException) {
            return "ошибка TLS — проверьте сертификат";
        }
        String text = exc.getMessage();
        if (text == null || text.trim().isEmpty()) {
            text = exc.getClass().getSimpleName();
        }
        if (text.startsWith("Failed to connect to")) {
            return "нет соединения — устройство недоступно";
        }
        if (text.contains("unexpected end of stream")) {
            return "соединение оборвалось — повторю сам";
        }
        if (text.contains("Connection reset") || text.contains("Connection refused")
                || text.contains("ECONNREFUSED")) {
            return "соединение отклонено — устройство недоступно";
        }
        if (text.contains("timed out") || text.contains("timeout")) {
            return "таймаут — устройство не ответило";
        }
        if (text.contains("CLEARTEXT")) {
            return "HTTP запрещён системой — нужен https";
        }
        text = text.replace('\n', ' ').trim();
        return text.length() > 120 ? text.substring(0, 120) + "…" : text;
    }
}
