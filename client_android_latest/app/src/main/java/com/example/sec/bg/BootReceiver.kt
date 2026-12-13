package com.example.sec.bg

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build

/** Brings the background connection back after a reboot or a task swipe. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val action = intent.action ?: return
        if (action != Intent.ACTION_BOOT_COMPLETED &&
            action != Intent.ACTION_LOCKED_BOOT_COMPLETED &&
            action != ACTION_RESTART
        ) {
            return
        }

        val saved = context.getSharedPreferences("sec", Context.MODE_PRIVATE)
            .getString("last_user", "").orEmpty()
        if (saved.isBlank()) return

        val service = Intent(context, MessagingService::class.java)
        if (Build.VERSION.SDK_INT >= 26) {
            context.startForegroundService(service)
        } else {
            context.startService(service)
        }
    }

    companion object {
        const val ACTION_RESTART = "com.example.sec.RESTART_SERVICE"
    }
}
