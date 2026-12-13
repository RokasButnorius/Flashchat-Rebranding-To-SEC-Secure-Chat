package com.example.sec.bg

import android.app.AlarmManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.SystemClock
import com.example.sec.data.Engine
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * Keeps the relay connection alive while the UI is closed.
 *
 * remoteMessaging is the foreground-service type Android added for exactly
 * this: one idle socket, no polling, no wake locks. The only visible cost is
 * the quiet persistent notification.
 */
class MessagingService : Service() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var ringTimeout: Job? = null

    private val listener: (JSONObject) -> Unit = { event ->
        when (event.optString("kind")) {
            "message" -> {
                val peer = event.optString("peer")
                val mine = event.optBoolean("mine", false)
                if (peer.isNotBlank() && !mine && !AppVisibility.showing(peer)) {
                    Notifier.message(this, peer, event.optString("text"))
                }
            }

            "rtc" -> when (event.optString("rtc_kind")) {
                "offer" -> if (!AppVisibility.callActive) {
                    val peer = event.optString("peer")
                    val payload = event.optString("payload")
                    if (peer.isNotBlank()) {
                        Notifier.incomingCall(this, peer, payload)
                        ringTimeout?.cancel()
                        ringTimeout = scope.launch {
                            delay(45_000)
                            if (!AppVisibility.callActive) Notifier.cancelCall(this@MessagingService)
                        }
                    }
                }

                "end" -> {
                    ringTimeout?.cancel()
                    Notifier.cancelCall(this)
                }
            }
        }
    }

    override fun onCreate() {
        super.onCreate()
        Notifier.createChannels(this)
        Notifier.cancelCall(this)
        EventBus.ensureStarted()
        EventBus.add(listener)

        val notification = Notifier.serviceNotification(this)
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(
                Notifier.SERVICE_ID, notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING,
            )
        } else {
            startForeground(Notifier.SERVICE_ID, notification)
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        scope.launch { ensureSession() }
        return START_STICKY
    }

    private fun ensureSession() {
        Engine.configure(filesDir.absolutePath)
        if (Engine.isLoggedIn()) return
        // The UI is driving login itself; don't race it.
        if (AppVisibility.resumed) return
        val saved = getSharedPreferences("sec", MODE_PRIVATE)
            .getString("last_user", "").orEmpty()
        if (saved.isBlank()) {
            stopSelf()
            return
        }
        val result = Engine.autoLogin(saved)
        if (!result.ok) {
            stopSelf()
        }
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        // Swiping the app away must not take the connection with it.
        val restart = Intent(this, BootReceiver::class.java)
            .setAction(BootReceiver.ACTION_RESTART)
        val pending = PendingIntent.getBroadcast(
            this, 42, restart,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val alarm = getSystemService(AlarmManager::class.java)
        alarm?.set(
            AlarmManager.ELAPSED_REALTIME,
            SystemClock.elapsedRealtime() + 2_000,
            pending,
        )
        super.onTaskRemoved(rootIntent)
    }

    override fun onDestroy() {
        EventBus.remove(listener)
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        fun start(context: Context) {
            val intent = Intent(context, MessagingService::class.java)
            if (Build.VERSION.SDK_INT >= 26) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, MessagingService::class.java))
        }
    }
}
