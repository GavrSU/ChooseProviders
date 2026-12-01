package ru.chooseproviders;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.os.IBinder;

/** Фоновый режим: держит сервер и расписание синхронизации живыми. */
public final class PeerService extends Service {
    public static final String ACTION_SYNC = "ru.chooseproviders.SYNC";
    private static final String CHANNEL = "peer_sync";
    private static final int NOTIFICATION = 8001;

    private Engine engine;

    private final Engine.Listener listener = this::updateNotification;

    @Override
    public void onCreate() {
        super.onCreate();
        createChannel();
        engine = Engine.get(this);
        engine.addListener(listener);
        startForeground(NOTIFICATION, buildNotification());
        engine.start();
        WatchdogReceiver.schedule(this, engine.state.interval());
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_SYNC.equals(intent.getAction())) {
            engine.requestSync("из уведомления");
        }
        startForeground(NOTIFICATION, buildNotification());
        engine.start();
        WatchdogReceiver.schedule(this, engine.state.interval());
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        engine.removeListener(listener);
        engine.stop();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void createChannel() {
        NotificationManager manager =
                (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager == null) {
            return;
        }
        NotificationChannel channel = new NotificationChannel(
                CHANNEL, "Сеть ChooseProviders", NotificationManager.IMPORTANCE_LOW);
        channel.setDescription("Состояние mesh-сети и синхронизация цен");
        channel.setShowBadge(false);
        manager.createNotificationChannel(channel);
    }

    private Notification buildNotification() {
        Intent open = new Intent(this, MainActivity.class);
        open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent content = PendingIntent.getActivity(
                this, 1, open, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);

        Intent sync = new Intent(this, PeerService.class);
        sync.setAction(ACTION_SYNC);
        PendingIntent syncIntent = PendingIntent.getService(
                this, 2, sync, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);

        String text = engine == null ? "Запуск…" : engine.statusLine();
        Notification.Builder builder = new Notification.Builder(this, CHANNEL)
                .setSmallIcon(R.drawable.ic_launcher)
                .setContentTitle("ChooseProviders · mesh")
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(
                        text + (engine == null ? "" : "\nСервер: "
                                + (engine.serverRunning() ? "слушает" : "выключен")
                                + " · каждые " + Format.interval(engine.state.interval()))))
                .setContentIntent(content)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setShowWhen(false)
                .addAction(0, "Синхронизировать", syncIntent);
        return builder.build();
    }

    private void updateNotification() {
        NotificationManager manager =
                (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager != null) {
            manager.notify(NOTIFICATION, buildNotification());
        }
    }
}
