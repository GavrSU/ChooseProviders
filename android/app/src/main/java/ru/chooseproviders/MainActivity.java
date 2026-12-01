package ru.chooseproviders;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.Intent;
import android.content.ComponentName;
import android.content.pm.PackageManager;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.Settings;
import android.text.InputType;
import android.view.Gravity;
import android.view.LayoutInflater;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.ScrollView;
import android.widget.Space;
import android.widget.Spinner;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.function.Consumer;

/**
 * Телефон как полноценный узел mesh-сети: свой сервер, автоматическая
 * синхронизация по интернету, схема сети и нормальная цена за 1M токенов.
 */
public final class MainActivity extends Activity {
    private Engine engine;
    private AppState state;

    private View screenNetwork;
    private LinearLayout screenPrices;
    private ScrollView screenSettings;
    private LinearLayout settingsBox;

    private LinearLayout tabNetwork;
    private LinearLayout tabPrices;
    private LinearLayout tabSettings;
    private TextView tabNetworkIcon;
    private TextView tabNetworkLabel;
    private TextView tabPricesIcon;
    private TextView tabPricesLabel;
    private TextView tabSettingsIcon;
    private TextView tabSettingsLabel;

    private TextView headerSub;
    private TextView netPill;
    private TextView netBig;
    private TextView netSub;
    private TextView meshHint;
    private TextView peersEmpty;
    private TextView pricesHead;
    private TextView modelsEmpty;
    private TextView chipBad;
    private TextView chipNormal;
    private TextView chipGood;
    private Button syncButton;

    private MeshView mesh;
    private ListView peersList;
    private ListView modelsList;

    private PeerAdapter peerAdapter;
    private ModelAdapter modelAdapter;

    private final List<Peer> peers = new ArrayList<>();
    private final List<ModelRow> rows = new ArrayList<>();
    private String selectedPeerId = "";
    private int tab = 0;
    private boolean buildingSettings;

    private final Handler ticker = new Handler(Looper.getMainLooper());
    private final Runnable tick = new Runnable() {
        @Override
        public void run() {
            refreshStatus();
            peerAdapter.notifyDataSetChanged();
            mesh.invalidate();
            pricesHead.setText(pricesHeadline());
            ticker.postDelayed(this, 5000);
        }
    };

    private final Engine.Listener engineListener = this::refreshAll;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        engine = Engine.get(this);
        state = engine.state;
        setContentView(R.layout.activity_main);
        bindViews();
        setupTabs();
        setupActions();

        peerAdapter = new PeerAdapter();
        modelAdapter = new ModelAdapter();
        peersList.setAdapter(peerAdapter);
        modelsList.setAdapter(modelAdapter);
        modelsList.setOnItemClickListener((parent, view, position, id) -> {
            if (position >= 0 && position < rows.size()) {
                showModelConditions(rows.get(position).model.key);
            }
        });
        peersList.setOnItemClickListener((parent, view, position, id) -> {
            if (position >= 0 && position < peers.size()) {
                selectedPeerId = peers.get(position).id;
                mesh.setSelected(selectedPeerId);
                showPeerDialog(peers.get(position));
            }
        });

        engine.addListener(engineListener);
        requestNotificationPermission();
        showTab(0);
        refreshAll();

        if (state.autoSync()) {
            startSyncService();
        } else {
            engine.start();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        engine.addListener(engineListener);
        engine.refreshNetworkState();
        if (state.autoSync()) {
            startSyncService();
        } else {
            engine.start();
        }
        refreshAll();
        if (tab == 2) {
            buildSettings();
        }
        ticker.removeCallbacks(tick);
        ticker.postDelayed(tick, 4000);
    }

    @Override
    protected void onPause() {
        ticker.removeCallbacks(tick);
        if (!state.autoSync()) {
            engine.stop();
        }
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        engine.removeListener(engineListener);
        super.onDestroy();
    }

    // ------------------------------------------------------------------ разметка

    private void bindViews() {
        screenNetwork = findViewById(R.id.screen_network);
        screenPrices = findViewById(R.id.screen_prices);
        screenSettings = findViewById(R.id.screen_settings);
        settingsBox = findViewById(R.id.settings_box);

        tabNetwork = findViewById(R.id.tab_network);
        tabPrices = findViewById(R.id.tab_prices);
        tabSettings = findViewById(R.id.tab_settings);
        tabNetworkIcon = findViewById(R.id.tab_network_icon);
        tabNetworkLabel = findViewById(R.id.tab_network_label);
        tabPricesIcon = findViewById(R.id.tab_prices_icon);
        tabPricesLabel = findViewById(R.id.tab_prices_label);
        tabSettingsIcon = findViewById(R.id.tab_settings_icon);
        tabSettingsLabel = findViewById(R.id.tab_settings_label);

        headerSub = findViewById(R.id.header_sub);
        netPill = findViewById(R.id.net_pill);
        netBig = findViewById(R.id.net_big);
        netSub = findViewById(R.id.net_sub);
        meshHint = findViewById(R.id.mesh_hint);
        peersEmpty = findViewById(R.id.peers_empty);
        pricesHead = findViewById(R.id.prices_head);
        modelsEmpty = findViewById(R.id.models_empty);
        chipBad = findViewById(R.id.chip_bad);
        chipNormal = findViewById(R.id.chip_normal);
        chipGood = findViewById(R.id.chip_good);
        syncButton = findViewById(R.id.btn_sync);

        mesh = findViewById(R.id.mesh);
        peersList = findViewById(R.id.peers_list);
        modelsList = findViewById(R.id.models_list);

        netPill.setBackgroundResource(R.drawable.bg_pill_offline);
        mesh.setOnNodeClick(peer -> {
            if (peer == null) {
                selectedPeerId = "";
                mesh.setSelected("");
                return;
            }
            selectedPeerId = peer.id;
            showPeerDialog(peer);
        });
    }

    private void setupTabs() {
        tabNetwork.setOnClickListener(v -> showTab(0));
        tabPrices.setOnClickListener(v -> showTab(1));
        tabSettings.setOnClickListener(v -> showTab(2));
        findViewById(R.id.btn_settings).setOnClickListener(v -> showTab(2));
    }

    private void showTab(int index) {
        tab = index;
        screenNetwork.setVisibility(index == 0 ? View.VISIBLE : View.GONE);
        screenPrices.setVisibility(index == 1 ? View.VISIBLE : View.GONE);
        screenSettings.setVisibility(index == 2 ? View.VISIBLE : View.GONE);
        if (index == 0) {
            screenNetwork.scrollTo(0, 0);
        }
        colorTab(tabNetworkIcon, tabNetworkLabel, index == 0);
        colorTab(tabPricesIcon, tabPricesLabel, index == 1);
        colorTab(tabSettingsIcon, tabSettingsLabel, index == 2);
        if (index == 2) {
            buildSettings();
        }
        if (index == 1) {
            rebuildModels();
        }
    }

    private void colorTab(TextView icon, TextView label, boolean selected) {
        int color = color(selected ? R.color.accent : R.color.text_muted);
        icon.setTextColor(color);
        label.setTextColor(color);
        label.setTypeface(null, selected ? Typeface.BOLD : Typeface.NORMAL);
    }

    private void setupActions() {
        syncButton.setOnClickListener(v -> syncNow("вручную"));
        findViewById(R.id.btn_check).setOnClickListener(v -> discoverNow());
        findViewById(R.id.btn_prices_update).setOnClickListener(v -> updatePrices());
        findViewById(R.id.btn_prices_sync).setOnClickListener(v -> updatePrices());
        findViewById(R.id.btn_conditions).setOnClickListener(v -> showConditions());
        findViewById(R.id.graph_button).setOnClickListener(v -> showGraphDialog());

        chipBad.setOnClickListener(v -> setScenario("bad"));
        chipNormal.setOnClickListener(v -> setScenario("normal"));
        chipGood.setOnClickListener(v -> setScenario("good"));
        styleChips();
    }

    private void syncNow(String reason) {
        engine.refreshNetworkState();
        // просим облако переопубликовать свежие снимки и сразу обмениваемся
        engine.requestCloudNow();
        engine.requestSync(reason);
        Toast.makeText(this, "Обмениваюсь данными с устройствами…", Toast.LENGTH_SHORT).show();
    }

    private void discoverNow() {
        engine.refreshNetworkState();
        // «Найти» только ищет устройства, данные обменивает «Синхронизировать»
        engine.discoverNow();
        Toast.makeText(this, "Ищу устройства в локальной сети и облаке…", Toast.LENGTH_SHORT).show();
    }

    private void updatePrices() {
        engine.refreshNetworkState();
        if (engine.canParsePrices()) {
            // настройка включена: телефон парсит сам и сразу раздаёт результат
            engine.requestPriceUpdate();
            Toast.makeText(this, "Проверяю цены на телефоне…", Toast.LENGTH_SHORT).show();
            return;
        }
        if (engine.parseEnabled()) {
            Toast.makeText(this, "Нет списка моделей — прошу сеть проверить цены…",
                    Toast.LENGTH_SHORT).show();
        } else {
            Toast.makeText(this, engine.desktopOnline()
                            ? "Прошу устройство в сети проверить цены…"
                            : "Нет устройства-парсера — обновит сам, когда появится",
                    Toast.LENGTH_SHORT).show();
        }
        engine.requestPriceUpdate();
    }

    /** «цены 12 мин назад (HOME-PC) · след. через 8 мин (HOME-PC)». */
    private String priceNote(boolean withPlan) {
        long at = engine.latestDataAt();
        if (at <= 0) {
            return "цен нет";
        }
        String text = "цены " + Format.age(at);
        String by = engine.latestDataBy();
        if (!by.isEmpty()) {
            text += " (" + by + ")";
        }
        if (withPlan) {
            long plan = SnapshotCache.parseTime(engine.planAt());
            if (plan > System.currentTimeMillis() - 60_000L) {
                text += " · след. " + Format.until(plan);
                if (!engine.planBy().isEmpty()) {
                    text += " (" + engine.planBy() + ")";
                }
            }
        }
        return text;
    }

    /** « · обновит цены через 8 мин» для узла, который следующий по плану. */
    private String planNoteFor(String name) {
        long plan = SnapshotCache.parseTime(engine.planAt());
        if (plan > System.currentTimeMillis() - 60_000L
                && !engine.planBy().isEmpty()
                && engine.planBy().equalsIgnoreCase(name)) {
            return " · обновит цены " + Format.until(plan);
        }
        return "";
    }

    // ------------------------------------------------------------------ состояние

    private void refreshAll() {
        refreshStatus();
        refreshPeers();
        rebuildModels();
    }

    private void refreshStatus() {
        peers.clear();
        peers.addAll(engine.peers());
        int online = 0;
        for (Peer peer : peers) {
            if (peer.online) {
                online++;
            }
        }

        boolean available = engine.networkAvailable();
        String connection = engine.connectionLabel();
        netPill.setText(connection);
        netPill.setBackgroundResource(available
                ? R.drawable.bg_pill_online : R.drawable.bg_pill_offline);
        netPill.setTextColor(color(available ? R.color.success : R.color.text_muted));

        if (!available) {
            netBig.setText("Нет сети");
            netSub.setText(engine.vpnActive()
                    ? "VPN не даёт выхода в интернет — жду сеть"
                    : "Проверьте Wi-Fi, мобильную сеть или VPN");
        } else if (peers.isEmpty()) {
            netBig.setText("Пока никого");
            netSub.setText("Добавьте адрес компьютера или телефона в настройках");
        } else {
            netBig.setText(online + " из " + peers.size() + " на связи");
            String last = engine.lastSync() > 0
                    ? "синхронизация " + Format.age(engine.lastSync())
                    : "синхронизации ещё не было";
            String data = priceNote(true);
            netSub.setText(last + " · " + data
                    + " · каждые " + Format.interval(state.interval())
                    + (engine.vpnActive() ? " · VPN" : "")
                    + cloudNote());
            if (engine.isSyncing()) {
                // не прячем возраст данных: видно и «идёт», и что было до этого
                netSub.setText("Идёт обмен… · " + last + " · " + data + cloudNote());
            }
        }

        syncButton.setEnabled(!engine.isSyncing());
        syncButton.setText(engine.isSyncing() ? "Синхронизация…" : "Синхронизировать");

        headerSub.setText(state.name() + " · каждые " + Format.interval(state.interval()));

        if (engine.serverRunning()) {
            String address = engine.advertiseUrl();
            String host = address.isEmpty() ? "—" : Net.hostLabel(address);
            meshHint.setText("Ваш адрес: " + host + " · сервер слушает");
        } else if (!state.serverEnabled()) {
            meshHint.setText("Сервер выключен — другие устройства вас не увидят");
        } else {
            meshHint.setText("Сервер не запустился"
                    + (engine.serverError().isEmpty() ? "" : ": " + engine.serverError()));
        }

        mesh.setData(peers, state.name(), selectedPeerId, engine.isSyncing());
    }

    private String cloudNote() {
        if (state.token().isEmpty() || !state.cloudEnabled()) {
            return "";
        }
        if (engine.cloudConnected()) {
            return " · облако ✓";
        }
        return " · облако: " + engine.cloudStatus();
    }

    private void refreshPeers() {
        peers.clear();
        peers.addAll(engine.peers());
        if (!selectedPeerId.isEmpty()) {
            boolean found = false;
            for (Peer peer : peers) {
                if (peer.id.equals(selectedPeerId)) {
                    found = true;
                }
            }
            if (!found) {
                selectedPeerId = "";
            }
        }
        peerAdapter.notifyDataSetChanged();
        peersEmpty.setVisibility(peers.isEmpty() ? View.VISIBLE : View.GONE);
        mesh.setData(peers, state.name(), selectedPeerId, engine.isSyncing());
    }

    private String pricesHeadline() {
        if (rows.isEmpty()) {
            return "Нет данных — синхронизируйтесь с компьютером";
        }
        double best = rows.get(0).best;
        for (ModelRow row : rows) {
            best = Math.min(best, row.best);
        }
        Estimate.Params params = state.params();
        String data = engine.latestDataAt() > 0
                ? " · " + priceNote(false) : "";
        return "Моделей: " + rows.size() + " · лучший 1M "
                + Format.money(best)
                + " · «" + params.scenarioTitle() + "» · кэш " + Math.round(params.cacheHit() * 100)
                + " % · C " + Format.compact(params.context) + " · O "
                + Format.compact(params.output) + data;
    }

    // ------------------------------------------------------------------ устройства

    private void showPeerDialog(Peer peer) {
        StringBuilder message = new StringBuilder();
        if (peer.cloud) {
            message.append("Канал: облако (шифрованный ретранслятор)\n");
        } else {
            message.append("Адрес: ").append(peer.url.isEmpty() ? "—" : Net.hostLabel(peer.url)).append('\n');
        }
        message.append("Статус: ").append(peer.online ? "в сети" : "нет связи").append('\n');
        if (peer.canParse) {
            message.append("Умеет проверять цены\n");
        }
        if (peer.online && peer.latency > 0) {
            message.append("Задержка: ").append(peer.latency).append(" мс\n");
        }
        message.append("Последняя синхронизация: ").append(Format.agoOr(peer.lastSync, "ещё не было")).append('\n');
        if (peer.name != null && peer.name.equalsIgnoreCase(engine.planBy())) {
            long plan = SnapshotCache.parseTime(engine.planAt());
            if (plan > System.currentTimeMillis() - 60_000L) {
                message.append("План: обновит цены ").append(Format.until(plan)).append('\n');
            }
        }
        if (peer.name != null && peer.name.equalsIgnoreCase(engine.latestDataBy())) {
            message.append("Последние цены спарсил этот узел\n");
        }
        if (peer.lastPush > 0) {
            message.append("Последняя отправка: ").append(Format.age(peer.lastPush)).append('\n');
        }
        if (peer.remotePeers > 0) {
            message.append("Видит других узлов: ").append(peer.remotePeers).append('\n');
        }
        if (!peer.error.isEmpty()) {
            message.append("Ошибка: ").append(peer.error).append('\n');
        }
        if (peer.auto) {
            message.append("Добавлен автоматически по общему токену");
        }

        String[] actions = peer.cloud
                ? new String[]{"Запросить свежие цены", "Закрыть"}
                : new String[]{"Синхронизировать", "Переименовать", "Удалить", "Закрыть"};
        new AlertDialog.Builder(this)
                .setTitle(peer.label())
                .setMessage(message.toString().trim())
                .setItems(actions, (dialog, which) -> {
                    if (which == 0) {
                        if (peer.cloud) {
                            engine.requestCloudNow();
                            toast("Прошу облако прислать свежие снимки");
                        } else {
                            syncNow("устройство " + peer.label());
                        }
                    } else if (which == 1 && !peer.cloud) {
                        renamePeer(peer);
                    } else if (which == 2 && !peer.cloud) {
                        confirmRemove(peer);
                    }
                })
                .show();
    }

    private void renamePeer(Peer peer) {
        if (peer.cloud) {
            return;
        }
        EditText input = new EditText(this);
        input.setText(peer.label());
        input.setSingleLine(true);
        input.setBackgroundResource(R.drawable.bg_input);
        input.setPadding(dp(12), dp(10), dp(12), dp(10));
        FrameLayout holder = new FrameLayout(this);
        FrameLayout.LayoutParams params = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.setMargins(dp(20), dp(8), dp(20), dp(4));
        input.setLayoutParams(params);
        holder.addView(input);

        new AlertDialog.Builder(this)
                .setTitle("Имя устройства")
                .setView(holder)
                .setPositiveButton("Сохранить", (dialog, which) -> {
                    state.renamePeer(peer.id, input.getText().toString());
                    refreshAll();
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    private void confirmRemove(Peer peer) {
        if (peer.cloud) {
            toast("Облачные узлы уходят сами, когда пропадают из сети");
            return;
        }
        new AlertDialog.Builder(this)
                .setTitle("Удалить устройство?")
                .setMessage(peer.label() + "\n" + peer.url
                        + "\n\nСнимки цен останутся в кэше.")
                .setPositiveButton("Удалить", (dialog, which) -> {
                    state.removePeer(peer.id);
                    if (peer.id.equals(selectedPeerId)) {
                        selectedPeerId = "";
                    }
                    refreshAll();
                    if (tab == 2) {
                        buildSettings();
                    }
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    private void addPeerDialog() {
        LinearLayout form = new LinearLayout(this);
        form.setOrientation(LinearLayout.VERTICAL);
        form.setPadding(dp(20), dp(8), dp(20), dp(4));

        EditText name = input("Название (необязательно)", InputType.TYPE_CLASS_TEXT);
        EditText url = input("http://100.64.0.2:8787", InputType.TYPE_TEXT_VARIATION_URI);
        url.setText("http://");
        url.setSelection(url.getText().length());

        form.addView(label("Название"));
        form.addView(name);
        form.addView(label("Адрес устройства"));
        form.addView(url);
        TextView note = new TextView(this);
        note.setText("Для связи через интернет используйте Tailscale/VPN-адрес "
                + "(обычно 100.x.x.x) или внешний адрес с проброшенным портом. "
                + "Для локальной сети подойдёт 192.168.x.x:8787.");
        note.setTextSize(11);
        note.setTextColor(color(R.color.text_muted));
        note.setPadding(0, dp(6), 0, 0);
        form.addView(note);

        new AlertDialog.Builder(this)
                .setTitle("Добавить устройство")
                .setView(form)
                .setPositiveButton("Добавить", (dialog, which) -> {
                    String address = Net.normalize(url.getText().toString());
                    if (!validAddress(address)) {
                        toast("Проверьте адрес: нужен http://host:port");
                        return;
                    }
                    if (Net.hostLabel(address).equals(Net.hostLabel(engine.advertiseUrl()))) {
                        toast("Это адрес этого же телефона");
                        return;
                    }
                    Peer peer = Peer.create(name.getText().toString(), address);
                    state.addPeer(peer);
                    engine.requestSync("новое устройство");
                    refreshAll();
                    buildSettings();
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    /** Тестовая сводка: какие модели сейчас проверяет сеть и кто их запросил. */
    private void showNetworkModels() {        Map<String, List<String>> sources = engine.requiredModelSources();
        StringBuilder body = new StringBuilder();
        body.append("Моделей к проверке: ").append(sources.size()).append('\n');
        if (!state.parseEnabled()) {
            body.append("Телефон сам не парсит: переключатель «Телефон сам парсит "
                    + "цены» выключен. Список показывает, какие модели нужны сети.\n");
        }
        if (sources.isEmpty()) {
            body.append("\nПока нечего проверять: нет своих моделей и ни одно "
                    + "устройство с моделями не в сети.");
        } else {
            body.append("Проверяются модели этого телефона и всех онлайн-устройств. "
                    + "В списке цен телефона видны только свои. Выключенные "
                    + "компьютеры запросы не тратят.\n\n");
            for (Map.Entry<String, List<String>> entry : sources.entrySet()) {
                body.append("• ").append(entry.getKey()).append('\n');
                body.append("   нужно: ").append(String.join(", ", entry.getValue()))
                        .append('\n');
            }
        }
        int online = 0;
        for (Peer peer : peers) {
            if (peer.online) {
                online++;
            }
        }
        body.append("\nУстройств в сети: ").append(online)
                .append(" · снимков в кэше: ").append(engine.cache.size());
        TextView text = text(body.toString(), 12, R.color.text);
        text.setTextIsSelectable(true);
        text.setLineSpacing(dp(3), 1f);
        ScrollView scroll = new ScrollView(this);
        scroll.setPadding(dp(20), dp(8), dp(20), dp(8));
        scroll.addView(text);
        new AlertDialog.Builder(this)
                .setTitle("Модели сети (тест)")
                .setView(scroll)
                .setPositiveButton("Закрыть", null)
                .setNeutralButton("Выбрать свои", (dialog, which) -> selectFromNetwork())
                .show();
    }

    /** Выбрать свои модели из тех, что сейчас есть в сети. */
    private void selectFromNetwork() {
        Map<String, List<String>> sources = engine.requiredModelSources();
        if (sources.isEmpty()) {
            toast("В сети пока нет моделей — включите компьютер или добавьте адрес вручную");
            return;
        }
        LinearLayout form = new LinearLayout(this);
        form.setOrientation(LinearLayout.VERTICAL);
        form.setPadding(dp(20), dp(8), dp(20), dp(4));
        Map<String, CheckBox> boxes = new LinkedHashMap<>();
        Set<String> current = new HashSet<>();
        for (String url : state.watchUrls()) {
            current.add(Engine.canonicalModelUrl(url));
        }
        for (Map.Entry<String, List<String>> entry : sources.entrySet()) {
            CheckBox box = new CheckBox(this);
            String url = entry.getKey();
            String model = url.contains("/models/")
                    ? url.substring(url.indexOf("/models/") + "/models/".length()) : url;
            box.setText(model + "\n" + String.join(", ", entry.getValue()));
            box.setTextSize(12);
            box.setChecked(current.contains(url));
            box.setPadding(0, dp(4), 0, dp(4));
            form.addView(box);
            boxes.put(url, box);
        }
        ScrollView scroll = new ScrollView(this);
        scroll.addView(form);
        new AlertDialog.Builder(this)
                .setTitle("Свои модели")
                .setView(scroll)
                .setPositiveButton("Сохранить", (dialog, which) -> {
                    List<String> list = new ArrayList<>();
                    for (Map.Entry<String, CheckBox> entry : boxes.entrySet()) {
                        if (entry.getValue().isChecked()) {
                            list.add(entry.getKey());
                        }
                    }
                    state.setWatchUrls(list, false);
                    engine.onParseSettingChanged();
                    if (state.parseEnabled() && !list.isEmpty()) {
                        engine.requestPriceUpdate();
                    }
                    buildSettings();
                    rebuildModels();
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    /** Список моделей routerai: обычно приходит с компьютера, но можно задать свой. */
    private void editWatchlist() {
        LinearLayout form = new LinearLayout(this);
        form.setOrientation(LinearLayout.VERTICAL);
        form.setPadding(dp(20), dp(8), dp(20), dp(4));

        EditText urls = new EditText(this);
        StringBuilder current = new StringBuilder();
        for (String url : state.watchUrls()) {
            if (current.length() > 0) {
                current.append('\n');
            }
            current.append(url);
        }
        urls.setText(current.toString());
        urls.setHint("https://routerai.ru/models/author/slug");
        urls.setTextSize(13);
        urls.setSingleLine(false);
        urls.setMinLines(4);
        urls.setGravity(Gravity.TOP | Gravity.START);
        urls.setInputType(InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_VARIATION_URI
                | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        urls.setBackgroundResource(R.drawable.bg_input);
        urls.setPadding(dp(12), dp(10), dp(12), dp(10));
        form.addView(urls);

        TextView note = new TextView(this);
        note.setText("По одному адресу на строку. Это модели именно этого телефона: "
                + "только они показываются на вкладке «Цены». Модели других устройств "
                + "добавляются к общей проверке автоматически, но этот список не меняют.");
        note.setTextSize(11);
        note.setTextColor(color(R.color.text_muted));
        note.setPadding(0, dp(6), 0, 0);
        form.addView(note);

        new AlertDialog.Builder(this)
                .setTitle("Модели для проверки")
                .setView(form)
                .setPositiveButton("Сохранить", (dialog, which) -> {
                    List<String> list = new ArrayList<>();
                    for (String line : urls.getText().toString().split("\n")) {
                        String entered = line.trim();
                        if (entered.isEmpty()) {
                            continue;
                        }
                        if (!PriceParser.supports(entered)) {
                            toast("Нужен адрес модели routerai.ru /models/…");
                            return;
                        }
                        String url = Engine.canonicalModelUrl(entered);
                        if (!list.contains(url)) {
                            list.add(url);
                        }
                    }
                    state.setWatchUrls(list, false);
                    engine.onParseSettingChanged();
                    if (list.isEmpty()) {
                        toast("Своих моделей нет — на телефоне цены показываться не будут");
                    } else if (state.parseEnabled()) {
                        engine.requestPriceUpdate();
                    }
                    buildSettings();
                    rebuildModels();
                })
                .setNeutralButton("Модели сети", (dialog, which) -> showNetworkModels())
                .setNegativeButton("Отмена", null)
                .show();
    }

    private static boolean validAddress(String url) {        if (url.isEmpty()) {
            return false;
        }
        try {
            Uri uri = Uri.parse(url);
            return uri.getHost() != null
                    && ("http".equals(uri.getScheme()) || "https".equals(uri.getScheme()));
        } catch (Exception exc) {
            return false;
        }
    }

    // ------------------------------------------------------------------ цены

    private void setScenario(String key) {
        state.setScenario(key);
        styleChips();
        rebuildModels();
    }

    private void styleChips() {
        String scenario = state.scenario();
        chipBad.setTextColor(color("bad".equals(scenario) ? R.color.accent : R.color.text_muted));
        chipNormal.setTextColor(color("normal".equals(scenario) ? R.color.accent : R.color.text_muted));
        chipGood.setTextColor(color("good".equals(scenario) ? R.color.accent : R.color.text_muted));
        chipBad.setBackgroundResource("bad".equals(scenario)
                ? R.drawable.bg_chip_selected : R.drawable.bg_chip);
        chipNormal.setBackgroundResource("normal".equals(scenario)
                ? R.drawable.bg_chip_selected : R.drawable.bg_chip);
        chipGood.setBackgroundResource("good".equals(scenario)
                ? R.drawable.bg_chip_selected : R.drawable.bg_chip);
    }

    private void rebuildModels() {
        Set<String> selected = selectedModelKeys();
        Map<String, ModelPrices> latest = new LinkedHashMap<>();
        JSONArray all = engine.cache.all();
        for (int i = 0; i < all.length(); i++) {
            JSONObject item = all.optJSONObject(i);
            if (item == null) {
                continue;
            }
            ModelPrices model = ModelPrices.fromSnapshot(item);
            if (model == null || model.quotes.isEmpty()) {
                continue;
            }
            // На телефоне показываем только свои выбранные модели. Снимки других
            // устройств остаются в кэше и участвуют в проверке, но в список не попадают.
            if (!selected.contains(model.key)) {
                continue;
            }
            ModelPrices known = latest.get(model.key);
            if (known == null || model.fetchedAt >= known.fetchedAt) {
                latest.put(model.key, model);
            }
        }
        rows.clear();
        for (ModelPrices model : latest.values()) {
            ModelRow row = new ModelRow();
            row.model = model;
            Estimate.Params params = state.paramsFor(model.key);
            for (Quote quote : model.quotes) {
                if (quote.input <= 0 || quote.output <= 0) {
                    continue;
                }
                Ranked ranked = new Ranked();
                ranked.quote = quote;
                ranked.estimate = Estimate.of(quote, params);
                row.ranked.add(ranked);
            }
            if (row.ranked.isEmpty()) {
                continue;
            }
            row.ranked.sort(Comparator.comparingDouble(
                    item -> item.estimate.fillPerMillion));
            row.best = row.ranked.get(0).estimate.fillPerMillion;
            rows.add(row);
        }
        rows.sort(Comparator.comparing(row -> row.model.title.toLowerCase(Locale.ROOT)));
        modelAdapter.notifyDataSetChanged();
        modelsEmpty.setVisibility(rows.isEmpty() ? View.VISIBLE : View.GONE);
        if (rows.isEmpty() && selected.isEmpty()) {
            modelsEmpty.setText("Свои модели не выбраны.\n"
                    + "Добавьте их в настройках → «Модели для проверки».");
        } else if (rows.isEmpty()) {
            modelsEmpty.setText("Цены появятся после синхронизации с компьютером.\n"
                    + "Или обновите их вручную в настройках.");
        }
        pricesHead.setText(pricesHeadline());
    }

    /** Ключи моделей, выбранных на этом телефоне. */
    private Set<String> selectedModelKeys() {
        Set<String> keys = new HashSet<>();
        for (String url : state.watchUrls()) {
            String modelId = RouterAiApi.modelId(url);
            if (!modelId.isEmpty()) {
                keys.add("routerai:" + modelId);
            }
        }
        return keys;
    }

    private void showModelConditions(String modelKey) {
        Estimate.Params base = state.paramsFor(modelKey);
        int own = state.modelContext(modelKey);
        LinearLayout form = new LinearLayout(this);
        form.setOrientation(LinearLayout.VERTICAL);
        form.setPadding(dp(20), dp(8), dp(20), dp(4));
        EditText context = input("316000", InputType.TYPE_CLASS_TEXT);
        context.setText(String.valueOf(base.context));
        form.addView(label("Лимит контекста для этой модели, токенов (C)"));
        form.addView(context);
        TextView note = new TextView(this);
        note.setText("После этого уровня начинается компактизация. "
                + "Сейчас " + (own > 0 ? "свой лимит" : "общий лимит")
                + " · ответ " + Format.tokens(base.output)
                + " · keep " + Math.round(base.keep * 100) + " %.");
        note.setTextSize(11);
        note.setTextColor(color(R.color.text_muted));
        note.setPadding(0, dp(8), 0, 0);
        form.addView(note);

        new AlertDialog.Builder(this)
                .setTitle("Условия модели")
                .setView(form)
                .setPositiveButton("Сохранить", (dialog, which) -> {
                    Integer value = Format.parseSize(context.getText().toString());
                    if (value == null || value < 1_000) {
                        toast("Лимит должен быть не меньше 1 000 токенов");
                        return;
                    }
                    state.setModelContext(modelKey, value);
                    rebuildModels();
                    toast("Лимит модели: " + Format.compact(value));
                })
                .setNeutralButton("Сбросить", (dialog, which) -> {
                    state.setModelContext(modelKey, 0);
                    rebuildModels();
                    toast("Снова общий лимит");
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    private void showGraphDialog() {
        List<ModelPrices> models = new ArrayList<>();
        for (ModelRow row : rows) {
            models.add(row.model);
        }
        if (models.isEmpty()) {
            toast("Сначала добавьте модели и получите цены");
            return;
        }
        new GraphDialog(this, models, state).show();
    }

    private void showConditions() {
        Estimate.Params params = state.params();
        LinearLayout form = new LinearLayout(this);
        form.setOrientation(LinearLayout.VERTICAL);
        form.setPadding(dp(20), dp(8), dp(20), dp(4));

        EditText context = input("316000", InputType.TYPE_CLASS_TEXT);
        context.setText(String.valueOf(params.context));
        EditText output = input("1024", InputType.TYPE_CLASS_TEXT);
        output.setText(String.valueOf(params.output));
        EditText cycles = input("3", InputType.TYPE_CLASS_NUMBER);
        cycles.setText(String.valueOf(params.cycles));
        EditText keep = input("15", InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_FLAG_DECIMAL);
        keep.setText(String.valueOf(Math.round(params.keep * 100)));

        form.addView(label("Контекст, токенов (C)"));
        form.addView(context);
        form.addView(label("Ответ, токенов (O)"));
        form.addView(output);
        form.addView(label("Циклов до компактизации (K)"));
        form.addView(cycles);
        form.addView(label("Остаётся после компактизации, %"));
        form.addView(keep);

        TextView note = new TextView(this);
        note.setText("Нормальная цена — сколько стоит 1M токенов в длинной сессии: "
                + "контекст растёт, сжимается и снова растёт, а часть входа приходит "
                + "из префиксного кэша. Сценарий задаёт долю попаданий в кэш. "
                + "Лимит можно задать отдельно: нажмите на карточку модели.");
        note.setTextSize(11);
        note.setTextColor(color(R.color.text_muted));
        note.setPadding(0, dp(8), 0, 0);
        form.addView(note);

        new AlertDialog.Builder(this)
                .setTitle("Условия расчёта")
                .setView(form)
                .setPositiveButton("Сохранить", (dialog, which) -> {
                    Integer c = Format.parseSize(context.getText().toString());
                    Integer o = Format.parseSize(output.getText().toString());
                    Integer k = Format.parseSize(cycles.getText().toString());
                    Integer p = Format.parseSize(keep.getText().toString());
                    if (c == null || o == null || k == null || p == null
                            || k < 1 || p < 0 || p >= 90) {
                        toast("Проверьте числа: keep от 0 до 89 %");
                        return;
                    }
                    state.setParams(new Estimate.Params(
                            c, o, Math.min(k, 50), p / 100.0, state.scenario()));
                    rebuildModels();
                })
                .setNegativeButton("Отмена", null)
                .show();
    }

    // ------------------------------------------------------------------ настройки

    private void buildSettings() {
        buildingSettings = true;
        engine.refreshNetworkState();
        settingsBox.removeAllViews();

        // этот телефон
        section("ЭТОТ ТЕЛЕФОН");
        LinearLayout identity = card();
        field(identity, "Имя в сети", state.name(), InputType.TYPE_CLASS_TEXT, value -> {
            state.setName(value);
            engine.restartDiscovery();
            engine.restartCloud();
            engine.notifyChanged();
        });
        field(identity, "Порт сервера", String.valueOf(state.port()), InputType.TYPE_CLASS_NUMBER, value -> {
            try {
                int port = Integer.parseInt(value.trim());
                if (port < 1024 || port > 65535) {
                    toast("Порт от 1024 до 65535");
                    return;
                }
                state.setPort(port);
                engine.restartServer();
                engine.restartDiscovery();
                engine.restartCloud();
                toast("Сервер слушает порт " + port);
            } catch (NumberFormatException exc) {
                toast("Порт — это число");
            }
        });

        identity.addView(label("Общий токен сети"));
        EditText tokenInput = input("длинный общий токен", InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        tokenInput.setText(state.token());
        tokenInput.setOnFocusChangeListener((v, hasFocus) -> {
            if (!hasFocus && !buildingSettings) {
                saveToken(tokenInput.getText().toString());
            }
        });
        tokenInput.setOnEditorActionListener((v, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_DONE) {
                tokenInput.clearFocus();
                saveToken(tokenInput.getText().toString());
                return true;
            }
            return false;
        });
        identity.addView(tokenInput);
        TextView tokenNote = text(
                "Одинаковый токен = одна сеть. Устройства найдут друг друга сами — "
                        + "в локальной сети и через облако. Придумайте длинный токен.",
                11, R.color.text_muted);
        tokenNote.setPadding(0, dp(6), 0, dp(4));
        identity.addView(tokenNote);

        LinearLayout tokenButtons = new LinearLayout(this);
        tokenButtons.setOrientation(LinearLayout.HORIZONTAL);
        Button generate = button("Сгенерировать", false, () -> {
            String token = randomToken();
            tokenInput.setText(token);
            saveToken(token);
            toast("Токен создан — передайте его другим устройствам");
        });
        tokenButtons.addView(generate, new LinearLayout.LayoutParams(0, dp(42), 1f));
        Button shareToken = button("Поделиться", false,
                () -> shareToken(tokenInput.getText().toString()));
        LinearLayout.LayoutParams shareParams = new LinearLayout.LayoutParams(0, dp(42), 1f);
        shareParams.leftMargin = dp(8);
        tokenButtons.addView(shareToken, shareParams);
        identity.addView(tokenButtons);

        field(identity, "Мой адрес для других (пусто — авто)",
                state.advertise(), InputType.TYPE_TEXT_VARIATION_URI, value -> {
                    state.setAdvertise(value);
                    engine.restartDiscovery();
                    engine.restartCloud();
                });
        toggle(identity, "HTTP-сервер включён", state.serverEnabled(), value -> {
            state.setServerEnabled(value);
            engine.restartServer();
            engine.restartDiscovery();
            engine.restartCloud();
            refreshStatus();
        });
        TextView serverState = text("", 12, R.color.text_muted);
        serverState.setPadding(0, dp(4), 0, dp(2));
        if (engine.serverRunning()) {
            serverState.setText("Слушает " + Net.hostLabel(engine.advertiseUrl())
                    + " · снимков " + engine.cache.size());
        } else if (!state.serverEnabled()) {
            serverState.setText("Выключен: телефон только забирает данные");
        } else {
            serverState.setText("Не запустился: " + engine.serverError());
        }
        identity.addView(serverState);
        add(identity);

        // синхронизация
        section("СИНХРОНИЗАЦИЯ");
        LinearLayout sync = card();
        TextView intervalLabel = text("Проверять связь", 12, R.color.text_muted);
        sync.addView(intervalLabel);
        Spinner spinner = new Spinner(this);
        ArrayAdapter<String> adapter = new ArrayAdapter<>(this,
                android.R.layout.simple_spinner_item, AppState.INTERVAL_LABELS);
        adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        spinner.setAdapter(adapter);
        spinner.setSelection(indexOfInterval(state.interval()), false);
        spinner.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override
            public void onItemSelected(AdapterView<?> parent, View view, int position, long id) {
                if (buildingSettings) {
                    return;
                }
                state.setInterval(AppState.INTERVALS[position]);
                engine.start();
                refreshStatus();
            }

            @Override
            public void onNothingSelected(AdapterView<?> parent) {
                // остаётся текущий интервал
            }
        });
        LinearLayout.LayoutParams spinnerParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        spinnerParams.topMargin = dp(4);
        sync.addView(spinner, spinnerParams);

        TextView intervalNote = text(
                "Для теста можно 30 секунд. В обычной работе 15 минут берегут батарею. "
                        + "При включении/выключении VPN синхронизация запускается сразу.",
                11, R.color.text_muted);
        intervalNote.setPadding(0, dp(4), 0, dp(4));
        sync.addView(intervalNote);

        toggle(sync, "Работать в фоне", state.autoSync(), value -> {
            state.setAutoSync(value);
            if (value) {
                startSyncService();
                toast("Сервер и синхронизация работают в фоне");
            } else {
                stopService(new Intent(this, PeerService.class));
                WatchdogReceiver.cancel(this);
                engine.stop();
                toast("Фоновая работа выключена");
            }
        });
        toggle(sync, "Запускать после перезагрузки", state.startOnBoot(),
                state::setStartOnBoot);
        Button find = button("Найти устройства", false, this::discoverNow);
        sync.addView(find, buttonParams());
        Button syncNow = button("Синхронизировать сейчас", true,
                () -> syncNow("настройки"));
        sync.addView(syncNow, buttonParams());
        add(sync);

        // цены: кто именно проверяет сайт
        section("ЦЕНЫ");
        LinearLayout pricesCard = card();
        toggle(pricesCard, "Телефон сам парсит цены", state.parseEnabled(), value -> {
            state.setParseEnabled(value);
            engine.onParseSettingChanged();
            toast(value
                    ? "Телефон может проверять цены сам"
                    : "Цены снова проверяет компьютер");
            buildSettings();
        });
        List<String> watch = state.watchUrls();
        StringBuilder parseText = new StringBuilder();
        if (state.parseEnabled()) {
            parseText.append("Своих моделей: ").append(watch.size());
            if (watch.isEmpty()) {
                parseText.append(". Выберите их кнопкой «Выбрать из сети» или "
                        + "впишите адреса вручную.");
            } else {
                parseText.append(". Модели всех онлайн-устройств добавляются к общей "
                        + "проверке автоматически, но в списке цен телефона "
                        + "показываются только свои.");
            }
            if (!engine.parseStatus().isEmpty()) {
                parseText.append("\nПоследняя проверка: ").append(engine.parseStatus());
            }
        } else {
            parseText.append("Телефон только просит компьютер проверить цены "
                    + "и раздаёт полученные данные остальным.");
        }
        TextView parseNote = text(parseText.toString(), 11, R.color.text_muted);
        parseNote.setPadding(0, dp(6), 0, 0);
        parseNote.setLineSpacing(dp(3), 1f);
        pricesCard.addView(parseNote);
        Button watchButton = button("Модели для проверки", false, this::editWatchlist);
        pricesCard.addView(watchButton, buttonParams());
        Button selectButton = button("Выбрать из сети", false, this::selectFromNetwork);
        pricesCard.addView(selectButton, buttonParams());
        Button networkButton = button("Модели сети (тест)", false, this::showNetworkModels);
        pricesCard.addView(networkButton, buttonParams());
        add(pricesCard);

        // облако
        section("ОБЛАКО (ЧЕРЕЗ ИНТЕРНЕТ)");
        LinearLayout cloudCard = card();
        toggle(cloudCard, "Облачная сеть по токену", state.cloudEnabled(), value -> {
            state.setCloudEnabled(value);
            engine.restartCloud();
            refreshStatus();
        });
        field(cloudCard, "Брокер", state.cloudBroker(),
                InputType.TYPE_TEXT_VARIATION_URI, value -> {
                    state.setCloudBroker(value);
                    engine.restartCloud();
                });
        TextView cloudState = text("Статус: " + engine.cloudStatus(),
                12, engine.cloudConnected() ? R.color.success : R.color.text_muted);
        cloudState.setPadding(0, dp(4), 0, dp(2));
        cloudCard.addView(cloudState);
        TextView cloudNote = text(
                "Присутствие и цены шифруются AES-GCM ключом из токена: брокер видит "
                        + "только зашифрованные пакеты. Работает даже если оба устройства "
                        + "за NAT и не видят друг друга напрямую.",
                11, R.color.text_muted);
        cloudNote.setPadding(0, dp(4), 0, 0);
        cloudCard.addView(cloudNote);
        Button cloudNow = button("Проверить облако", false, () -> {
            engine.restartCloud();
            engine.requestCloudNow();
            toast("Переподключаюсь к облаку…");
        });
        cloudCard.addView(cloudNow, buttonParams());
        add(cloudCard);

        // устройства
        section("УСТРОЙСТВА И MESH");
        LinearLayout devices = card();
        if (peers.isEmpty()) {
            devices.addView(text("Пока никого. Добавьте адрес компьютера или телефона.",
                    12, R.color.text_muted));
        } else {
            for (Peer peer : peers) {
                devices.addView(peerRow(peer));
            }
        }
        Button addPeer = button("Добавить адрес", false, this::addPeerDialog);
        devices.addView(addPeer, buttonParams());
        TextView meshNote = text(
                "Адреса добавляются сами, когда устройство стучится к вам. "
                        + "Через интернет нужен общий канал: Tailscale, WireGuard или "
                        + "проброс порта на роутере.",
                11, R.color.text_muted);
        meshNote.setPadding(0, dp(6), 0, 0);
        devices.addView(meshNote);
        add(devices);

        // доступ и надёжность
        section("ДОСТУП И НАДЁЖНОСТЬ");
        LinearLayout access = card();
        StringBuilder addresses = new StringBuilder();
        for (String[] item : Net.addresses()) {
            addresses.append(item[0]).append(" · ").append(item[1]).append('\n');
        }
        if (addresses.length() == 0) {
            addresses.append("Нет сетевых адресов — проверьте Wi-Fi/VPN");
        }
        addresses.append("VPN: ").append(engine.vpnActive() ? "включён" : "выключен");
        TextView addressText = text(addresses.toString().trim(), 12, R.color.text);
        addressText.setLineSpacing(dp(3), 1f);
        access.addView(addressText);

        Button share = button("Поделиться адресом", false, () -> shareAddress());
        access.addView(share, buttonParams());

        PowerManager power = (PowerManager) getSystemService(POWER_SERVICE);
        boolean ignoring = power != null
                && power.isIgnoringBatteryOptimizations(getPackageName());
        TextView batteryState = text(ignoring
                        ? "Система не усыпляет приложение"
                        : "Система может усыпить приложение в фоне",
                12, ignoring ? R.color.success : R.color.warning);
        batteryState.setPadding(0, dp(6), 0, 0);
        access.addView(batteryState);
        if (!ignoring) {
            Button battery = button("Разрешить работу в фоне", false, this::requestBattery);
            access.addView(battery, buttonParams());
        }
        Button autostart = button("Автозапуск в системе", false, this::openAutostart);
        access.addView(autostart, buttonParams());
        TextView miuiNote = text(
                "На MIUI/Xiaomi включите автозапуск и снимите ограничения батареи: "
                        + "иначе система выгружает фоновый сервис. На других прошивках "
                        + "достаточно разрешить работу в фоне.",
                11, R.color.text_muted);
        miuiNote.setPadding(0, dp(6), 0, 0);
        access.addView(miuiNote);
        add(access);

        // данные
        section("ДАННЫЕ");
        LinearLayout data = card();
        data.addView(text("Снимков в кэше: " + engine.cache.size()
                        + " · последние: " + Format.agoOr(engine.cache.newest(), "нет"),
                12, R.color.text));
        Button clear = button("Очистить кэш цен", false, () -> new AlertDialog.Builder(this)
                .setTitle("Очистить кэш?")
                .setMessage("Снимки цен будут удалены с телефона. "
                        + "Следующая синхронизация заберёт их заново.")
                .setPositiveButton("Очистить", (dialog, which) -> {
                    engine.cache.clear();
                    rebuildModels();
                    buildSettings();
                })
                .setNegativeButton("Отмена", null)
                .show());
        data.addView(clear, buttonParams());
        add(data);

        TextView about = text("ChooseProviders для Android · версия 2.1\n"
                + "Телефон не трогает конфиг OpenCode — только цены и обмен данными.",
                11, R.color.text_muted);
        about.setPadding(dp(4), dp(14), dp(4), dp(8));
        settingsBox.addView(about);

        buildingSettings = false;
    }

    private View peerRow(Peer peer) {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setPadding(0, dp(6), 0, dp(6));

        LinearLayout texts = new LinearLayout(this);
        texts.setOrientation(LinearLayout.VERTICAL);
        texts.setLayoutParams(new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        TextView name = text(peer.label() + (peer.online ? " · в сети" : " · нет связи"),
                14, R.color.text);
        name.setTypeface(null, Typeface.BOLD);
        TextView url = text(peer.cloud ? "облако · найден по токену" : Net.hostLabel(peer.url),
                11, R.color.text_muted);
        texts.addView(name);
        texts.addView(url);
        row.addView(texts);

        if (!peer.cloud) {
            TextView remove = text("Удалить", 12, R.color.danger);
            remove.setPadding(dp(10), dp(8), dp(4), dp(8));
            remove.setOnClickListener(v -> confirmRemove(peer));
            row.addView(remove);
        }
        return row;
    }

    private void saveToken(String value) {
        String token = value == null ? "" : value.trim();
        if (token.equals(state.token())) {
            return;
        }
        state.setToken(token);
        engine.restartDiscovery();
        engine.restartCloud();
        refreshStatus();
        toast(token.isEmpty()
                ? "Токен очищен: только локальная сеть"
                : "Токен сохранён, ищу устройства");
    }

    private static String randomToken() {
        byte[] data = new byte[16];
        new java.security.SecureRandom().nextBytes(data);
        StringBuilder out = new StringBuilder();
        for (byte b : data) {
            out.append(String.format("%02x", b));
        }
        return out.toString();
    }

    private void shareToken(String token) {
        String value = token == null ? "" : token.trim();
        if (value.isEmpty()) {
            toast("Сначала создайте токен");
            return;
        }
        Intent send = new Intent(Intent.ACTION_SEND);
        send.setType("text/plain");
        send.putExtra(Intent.EXTRA_TEXT,
                "ChooseProviders — токен сети:\n" + value
                        + "\nБрокер: " + state.cloudBroker()
                        + "\nВставьте этот токен в настройках другого устройства.");
        startActivity(Intent.createChooser(send, "Передать токен"));
    }

    private void shareAddress() {
        String address = engine.advertiseUrl();
        if (address.isEmpty()) {
            toast("Сервер выключен или нет сетевого адреса");
            return;
        }
        Intent send = new Intent(Intent.ACTION_SEND);
        send.setType("text/plain");
        send.putExtra(Intent.EXTRA_TEXT,
                "ChooseProviders: " + address + "\nИмя: " + state.name());
        startActivity(Intent.createChooser(send, "Поделиться адресом"));
    }

    private void requestBattery() {
        try {
            Intent intent = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS);
            intent.setData(Uri.parse("package:" + getPackageName()));
            startActivity(intent);
        } catch (Exception exc) {
            try {
                startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS));
            } catch (Exception ignored) {
                toast("Откройте настройки батареи вручную");
            }
        }
    }

    /** Экран автозапуска у MIUI/Xiaomi, Huawei, Oppo; иначе — карточка приложения. */
    private void openAutostart() {
        String[][] targets = {
                {"com.miui.securitycenter",
                        "com.miui.permcenter.autostart.AutoStartManagementActivity"},
                {"com.miui.powerkeeper",
                        "com.miui.powerkeeper.ui.HiddenAppsConfigActivity"},
                {"com.huawei.systemmanager",
                        "com.huawei.systemmanager.startupmgr.ui.StartupNormalAppListActivity"},
                {"com.coloros.safecenter",
                        "com.coloros.safecenter.permission.startup.StartupAppListActivity"},
                {"com.oplus.safecenter",
                        "com.oplus.safecenter.permission.startup.StartupAppListActivity"},
        };
        for (String[] target : targets) {
            try {
                Intent intent = new Intent();
                intent.setComponent(new ComponentName(target[0], target[1]));
                startActivity(intent);
                toast("Включите автозапуск для ChooseProviders");
                return;
            } catch (Exception ignored) {
                // пробуем следующий экран
            }
        }
        try {
            startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.parse("package:" + getPackageName())));
        } catch (Exception exc) {
            toast("Откройте настройки приложения вручную");
        }
    }

    private void startSyncService() {
        Intent intent = new Intent(this, PeerService.class);
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(intent);
            } else {
                startService(intent);
            }
        } catch (Exception exc) {
            engine.start();
        }
    }

    private void requestNotificationPermission() {
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 7);
        }
    }

    // ------------------------------------------------------------------ помощники ui

    private void section(String title) {
        TextView view = text(title, 11, R.color.text_muted);
        view.setTypeface(null, Typeface.BOLD);
        view.setPadding(dp(4), dp(14), dp(4), dp(6));
        settingsBox.addView(view);
    }

    private LinearLayout card() {
        LinearLayout view = new LinearLayout(this);
        view.setOrientation(LinearLayout.VERTICAL);
        view.setBackgroundResource(R.drawable.bg_card);
        view.setPadding(dp(14), dp(12), dp(14), dp(12));
        return view;
    }

    private void add(View view) {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.bottomMargin = dp(2);
        settingsBox.addView(view, params);
    }

    private TextView text(String value, float sizeSp, int colorId) {
        TextView view = new TextView(this);
        view.setText(value);
        view.setTextSize(sizeSp);
        view.setTextColor(color(colorId));
        return view;
    }

    private TextView label(String value) {
        TextView view = text(value, 11.5f, R.color.text_muted);
        view.setPadding(0, dp(8), 0, 0);
        return view;
    }

    private EditText input(String hint, int type) {
        EditText view = new EditText(this);
        view.setHint(hint);
        view.setTextSize(14);
        view.setSingleLine(true);
        view.setInputType(type);
        view.setBackgroundResource(R.drawable.bg_input);
        view.setPadding(dp(12), dp(10), dp(12), dp(10));
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        params.topMargin = dp(4);
        view.setLayoutParams(params);
        return view;
    }

    private void field(LinearLayout card, String title, String value, int type,
                       Consumer<String> save) {
        card.addView(label(title));
        EditText view = input(title, type);
        view.setText(value);
        view.setOnFocusChangeListener((v, hasFocus) -> {
            if (!hasFocus && !buildingSettings) {
                save.accept(view.getText().toString());
            }
        });
        view.setOnEditorActionListener((v, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_DONE) {
                view.clearFocus();
                save.accept(view.getText().toString());
                return true;
            }
            return false;
        });
        card.addView(view);
    }

    private void toggle(LinearLayout card, String title, boolean checked,
                        Consumer<Boolean> save) {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setPadding(0, dp(6), 0, dp(2));
        TextView label = text(title, 14, R.color.text);
        label.setLayoutParams(new LinearLayout.LayoutParams(0,
                ViewGroup.LayoutParams.WRAP_CONTENT, 1f));
        Switch toggle = new Switch(this);
        toggle.setChecked(checked);
        toggle.setOnCheckedChangeListener((button, value) -> {
            if (!buildingSettings) {
                save.accept(value);
            }
        });
        row.addView(label);
        row.addView(toggle);
        card.addView(row);
    }

    private Button button(String title, boolean primary, Runnable click) {
        Button view = new Button(this);
        view.setText(title);
        view.setAllCaps(false);
        view.setTextSize(14);
        view.setBackgroundResource(primary ? R.drawable.bg_button : R.drawable.bg_button_soft);
        view.setTextColor(color(primary ? R.color.accent_text : R.color.text));
        view.setOnClickListener(v -> click.run());
        return view;
    }

    private LinearLayout.LayoutParams buttonParams() {
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(46));
        params.topMargin = dp(10);
        return params;
    }

    private static int indexOfInterval(int seconds) {
        for (int i = 0; i < AppState.INTERVALS.length; i++) {
            if (AppState.INTERVALS[i] == seconds) {
                return i;
            }
        }
        return 3;
    }

    private int color(int id) {
        return getResources().getColor(id, getTheme());
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private void toast(String text) {
        Toast.makeText(this, text, Toast.LENGTH_SHORT).show();
    }

    // ------------------------------------------------------------------ адаптеры

    private final class PeerAdapter extends BaseAdapter {
        private final LayoutInflater inflater =
                (LayoutInflater) getSystemService(Context.LAYOUT_INFLATER_SERVICE);

        @Override
        public int getCount() {
            return peers.size();
        }

        @Override
        public Object getItem(int position) {
            return peers.get(position);
        }

        @Override
        public long getItemId(int position) {
            return position;
        }

        @Override
        public View getView(int position, View convertView, ViewGroup parent) {
            View view = convertView != null
                    ? convertView
                    : inflater.inflate(R.layout.item_peer, parent, false);
            Peer peer = peers.get(position);

            View dot = view.findViewById(R.id.dot);
            TextView name = view.findViewById(R.id.peer_name);
            TextView badge = view.findViewById(R.id.peer_badge);
            TextView sub = view.findViewById(R.id.peer_sub);

            dot.setBackgroundResource(peer.online
                    ? R.drawable.dot_online : R.drawable.dot_offline);
            name.setText(peer.label());
            badge.setBackgroundResource(peer.online
                    ? R.drawable.bg_pill_online : R.drawable.bg_pill_offline);
            badge.setTextColor(color(peer.online ? R.color.success : R.color.text_muted));
            badge.setText(peer.online ? "в сети" : "нет связи");

            StringBuilder info = new StringBuilder();
            if (peer.cloud) {
                info.append("облако · шифрованный канал · ")
                        .append(Format.agoOr(peer.lastSeen, "нет данных"));
                info.append(planNoteFor(peer.label()));
                sub.setText(info.toString());
                return view;
            }
            info.append(Net.hostLabel(peer.url));
            if (peer.online && peer.latency > 0) {
                info.append(" · ").append(peer.latency).append(" мс");
            }
            info.append(" · ");
            info.append(peer.lastSync > 0
                    ? "синхр. " + Format.age(peer.lastSync)
                    : "ещё не синхронизировался");
            if (peer.auto) {
                info.append(" · найден сам");
            }
            info.append(planNoteFor(peer.label()));
            if (!peer.online && !peer.error.isEmpty()) {
                info.append('\n').append(peer.error);
            }
            sub.setText(info.toString());
            return view;
        }
    }

    private static final class Ranked {
        Quote quote;
        Estimate.Result estimate;
    }

    private static final class ModelRow {
        ModelPrices model;
        final List<Ranked> ranked = new ArrayList<>();
        double best;
    }

    private final class ModelAdapter extends BaseAdapter {
        private final LayoutInflater inflater =
                (LayoutInflater) getSystemService(Context.LAYOUT_INFLATER_SERVICE);

        @Override
        public int getCount() {
            return rows.size();
        }

        @Override
        public Object getItem(int position) {
            return rows.get(position);
        }

        @Override
        public long getItemId(int position) {
            return position;
        }

        @Override
        public View getView(int position, View convertView, ViewGroup parent) {
            View view = convertView != null
                    ? convertView
                    : inflater.inflate(R.layout.item_model, parent, false);
            ModelRow row = rows.get(position);
            ModelPrices model = row.model;

            TextView title = view.findViewById(R.id.title);
            TextView best = view.findViewById(R.id.best);
            TextView subtitle = view.findViewById(R.id.subtitle);
            LinearLayout providers = view.findViewById(R.id.providers);

            title.setText(model.title);
            best.setText("1M " + Format.money(row.best));

            double cheapest = Double.MAX_VALUE;
            for (Quote quote : model.quotes) {
                if (quote.input > 0) {
                    cheapest = Math.min(cheapest, quote.input);
                }
            }
            if (cheapest == Double.MAX_VALUE) {
                cheapest = 0;
            }
            Estimate.Params modelParams = state.paramsFor(model.key);
            subtitle.setText(providersLabel(model.quotes.size())
                    + " · вход от " + Format.money(cheapest)
                    + " · лимит " + Format.compact(modelParams.context)
                    + " · " + model.fetchedLabel()
                    + " · кэш " + Math.round(modelParams.cacheHit() * 100) + " %");

            providers.removeAllViews();
            int shown = Math.min(5, row.ranked.size());
            for (int i = 0; i < shown; i++) {
                providers.addView(providerRow(row.ranked.get(i), i == 0));
            }
            if (row.ranked.size() > shown) {
                TextView more = text("… ещё " + (row.ranked.size() - shown)
                        + " провайдеров", 11, R.color.text_muted);
                more.setPadding(0, dp(4), 0, 0);
                providers.addView(more);
            }
            return view;
        }
    }

    private View providerRow(Ranked ranked, boolean best) {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.VERTICAL);
        row.setPadding(0, dp(4), 0, dp(4));

        TextView head = text((best ? "★ " : "") + ranked.quote.provider
                        + " — 1M: " + Format.money(ranked.estimate.fillPerMillion),
                12.5f, best ? R.color.success : R.color.text);
        head.setTypeface(null, best ? Typeface.BOLD : Typeface.NORMAL);
        row.addView(head);

        String cache = ranked.quote.cache == null ? "нет" : Format.money(ranked.quote.cache);
        String cacheWrite = ranked.quote.cacheWrite == null
                ? "" : " · кэш зап. " + Format.money(ranked.quote.cacheWrite);
        TextView detail = text("вход " + Format.money(ranked.quote.input)
                        + " · выход " + Format.money(ranked.quote.output)
                        + " · кэш " + cache + cacheWrite
                        + " · норм. " + Format.perMillion(ranked.estimate.perMillion),
                10.5f, R.color.text_muted);
        detail.setPadding(dp(2), dp(1), 0, 0);
        row.addView(detail);
        return row;
    }

    private static String providersLabel(int count) {
        int mod10 = count % 10;
        int mod100 = count % 100;
        if (mod10 == 1 && mod100 != 11) {
            return count + " провайдер";
        }
        if (mod10 >= 2 && mod10 <= 4 && !(mod100 >= 12 && mod100 <= 14)) {
            return count + " провайдера";
        }
        return count + " провайдеров";
    }
}
