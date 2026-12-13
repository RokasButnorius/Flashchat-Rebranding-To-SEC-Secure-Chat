package com.example.sec.calls

import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.content.ContextCompat
import com.example.sec.bg.Notifier

/** Keeps microphone access alive if the call screen is locked or hidden. */
class CallService : Service() {
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val peer = intent?.getStringExtra(EXTRA_PEER).orEmpty()
        val projection = intent?.getBooleanExtra(EXTRA_PROJECTION, false) == true
        val notification = Notifier.ongoingCall(this, peer)
        if (Build.VERSION.SDK_INT >= 34) {
            var types = ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
            if (projection) types = types or ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION
            startForeground(SERVICE_ID, notification, types)
        } else {
            startForeground(SERVICE_ID, notification)
        }
        return START_NOT_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        private const val EXTRA_PEER = "peer"
        private const val EXTRA_PROJECTION = "projection"
        private const val SERVICE_ID = 3000

        fun start(context: Context, peer: String) {
            val intent = Intent(context, CallService::class.java).putExtra(EXTRA_PEER, peer)
            ContextCompat.startForegroundService(context, intent)
        }

        /** Promote the running call service so Android lets us capture the
         *  screen; must happen before the projection permission is used. */
        fun startProjection(context: Context, peer: String) {
            val intent = Intent(context, CallService::class.java)
                .putExtra(EXTRA_PEER, peer)
                .putExtra(EXTRA_PROJECTION, true)
            ContextCompat.startForegroundService(context, intent)
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, CallService::class.java))
        }
    }
}
