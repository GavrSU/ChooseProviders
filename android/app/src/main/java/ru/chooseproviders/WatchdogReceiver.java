package ru.chooseproviders;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.os.SystemClock;

/**
 * Страховка: раз в интервал будит сервис, если система или «чистильщик» MIUI
 * успели его остановить. Будильники не точные — батарею почти не тратят.
 */
public final class WatchdogReceiver extends BroadcastReceiver {
    private static final int REQUEST = 4101;

    @Override
    public void onReceive(Context context, Intent intent) {
        AppState state = new AppState(context);
        if (!state.autoSync()) {
            return;
        }
        try {
            Intent service = new Intent(context, PeerService.class);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(service);
            } else {
                context.startService(service);
            }
        } catch (Exception ignored) {
            // при следующем запуске приложения всё поднимется
        }
        schedule(context, state.interval());
    }

    public static void schedule(Context context, int intervalSeconds) {
        AlarmManager manager =
                (AlarmManager) context.getSystemService(Context.ALARM_SERVICE);
        if (manager == null) {
            return;
        }
        Intent intent = new Intent(context, WatchdogReceiver.class);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent pending = PendingIntent.getBroadcast(context, REQUEST, intent, flags);
        long delay = Math.max(15 * 60, Math.max(60, intervalSeconds)) * 1000L;
        try {
            manager.setAndAllowWhileIdle(
                    AlarmManager.ELAPSED_REALTIME_WAKEUP,
                    SystemClock.elapsedRealtime() + delay,
                    pending);
        } catch (Exception ignored) {
            // без будильника останутся сетевые колбэки и foreground-сервис
        }
    }

    public static void cancel(Context context) {
        AlarmManager manager =
                (AlarmManager) context.getSystemService(Context.ALARM_SERVICE);
        if (manager == null) {
            return;
        }
        Intent intent = new Intent(context, WatchdogReceiver.class);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent pending = PendingIntent.getBroadcast(context, REQUEST, intent, flags);
        manager.cancel(pending);
    }
}
