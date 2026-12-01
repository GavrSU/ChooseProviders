package ru.chooseproviders;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Build;

/**
 * Возвращает приложение в строй после перезагрузки, обновления и разблокировки.
 * На MIUI дополнительно нужно разрешить автозапуск в системных настройках.
 */
public final class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null || intent.getAction() == null) {
            return;
        }
        String action = intent.getAction();
        if (!Intent.ACTION_BOOT_COMPLETED.equals(action)
                && !Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)
                && !Intent.ACTION_USER_UNLOCKED.equals(action)) {
            return;
        }
        AppState state = new AppState(context);
        if (!state.autoSync() || !state.startOnBoot()) {
            return;
        }
        Intent service = new Intent(context, PeerService.class);
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(service);
            } else {
                context.startService(service);
            }
            WatchdogReceiver.schedule(context, state.interval());
        } catch (Exception ignored) {
            // система может не разрешить старт из фона — запустится при открытии
        }
    }
}
