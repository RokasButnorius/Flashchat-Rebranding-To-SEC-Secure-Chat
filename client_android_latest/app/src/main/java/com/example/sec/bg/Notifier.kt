package com.example.sec.bg

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.RingtoneManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.Person
import com.example.sec.MainActivity
import com.example.sec.R
import com.example.sec.calls.CallActivity

object Notifier {
    const val CH_SERVICE = "sec_service"
    const val CH_MESSAGES = "sec_messages"
    const val CH_CALLS = "sec_calls"

    const val SERVICE_ID = 1000
    const val CALL_ID = 2000

    fun createChannels(context: Context) {
        if (Build.VERSION.SDK_INT < 26) return
        val manager = context.getSystemService(NotificationManager::class.java) ?: return

        manager.createNotificationChannel(
            NotificationChannel(
                CH_SERVICE,
                "Background connection",
                NotificationManager.IMPORTANCE_MIN,
            ).apply {
                setShowBadge(false)
                lockscreenVisibility = Notification.VISIBILITY_SECRET
            }
        )
        manager.createNotificationChannel(
            NotificationChannel(
                CH_MESSAGES,
                "Messages",
                NotificationManager.IMPORTANCE_DEFAULT,
            ).apply {
                setShowBadge(true)
                lockscreenVisibility = Notification.VISIBILITY_PRIVATE
            }
        )
        manager.createNotificationChannel(
            NotificationChannel(
                CH_CALLS,
                "Calls",
                NotificationManager.IMPORTANCE_HIGH,
            ).apply {
                setShowBadge(true)
                lockscreenVisibility = Notification.VISIBILITY_PUBLIC
                val ringtone = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE)
                setSound(
                    ringtone,
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                        .build(),
                )
                enableVibration(true)
                vibrationPattern = longArrayOf(0, 800, 600, 800)
            }
        )
    }

    private fun allowed(context: Context): Boolean =
        Build.VERSION.SDK_INT < 33 || NotificationManagerCompat.from(context).areNotificationsEnabled()

    fun serviceNotification(context: Context): Notification {
        val open = PendingIntent.getActivity(
            context, 0, Intent(context, MainActivity::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(context, CH_SERVICE)
            .setSmallIcon(R.drawable.ic_sec_notify)
            .setContentTitle("SEC")
            .setContentText("Listening for messages")
            .setContentIntent(open)
            .setAutoCancel(false)
            .setSilent(true)
            .setPriority(NotificationCompat.PRIORITY_MIN)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .build()
    }

    fun message(context: Context, peer: String, text: String) {
        if (!allowed(context)) return
        val them = Person.Builder().setName(peer).setImportant(true).build()
        val me = Person.Builder().setName("You").build()
        val open = PendingIntent.getActivity(
            context,
            peer.hashCode(),
            Intent(context, MainActivity::class.java)
                .putExtra("peer", peer)
                .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val notification = NotificationCompat.Builder(context, CH_MESSAGES)
            .setSmallIcon(R.drawable.ic_sec_notify)
            .setStyle(
                NotificationCompat.MessagingStyle(me)
                    .addMessage(text, System.currentTimeMillis(), them)
            )
            .setContentTitle(peer)
            .setContentText(text)
            .setContentIntent(open)
            .setAutoCancel(true)
            .setCategory(NotificationCompat.CATEGORY_MESSAGE)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .setPublicVersion(
                NotificationCompat.Builder(context, CH_MESSAGES)
                    .setSmallIcon(R.drawable.ic_sec_notify)
                    .setContentTitle("New message from $peer")
                    .setContentText("Open SEC to read it")
                    .setContentIntent(open)
                    .setAutoCancel(true)
                    .build()
            )
            .build()
        NotificationManagerCompat.from(context).notify(peer.hashCode(), notification)
    }

    fun incomingCall(context: Context, peer: String, offerJson: String) {
        if (!allowed(context)) return
        val person = Person.Builder().setName(peer).setImportant(true).build()

        val decline = PendingIntent.getBroadcast(
            context, 2001,
            Intent(context, CallActionReceiver::class.java)
                .setAction(CallActionReceiver.ACTION_DECLINE)
                .putExtra("peer", peer),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val answer = PendingIntent.getBroadcast(
            context, 2002,
            Intent(context, CallActionReceiver::class.java)
                .setAction(CallActionReceiver.ACTION_ANSWER)
                .putExtra("peer", peer)
                .putExtra("offer", offerJson),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val open = PendingIntent.getActivity(
            context, 2004,
            Intent(context, CallActivity::class.java)
                .putExtra(CallActivity.EXTRA_PEER, peer)
                .putExtra(CallActivity.EXTRA_DIRECTION, CallActivity.DIRECTION_INCOMING)
                .putExtra(CallActivity.EXTRA_OFFER, offerJson)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

        val notification = NotificationCompat.Builder(context, CH_CALLS)
            .setSmallIcon(R.drawable.ic_sec_notify)
            .setStyle(NotificationCompat.CallStyle.forIncomingCall(person, decline, answer))
            .setContentIntent(open)
            .setFullScreenIntent(open, true)
            .setCategory(NotificationCompat.CATEGORY_CALL)
            .setOngoing(true)
            .setAutoCancel(false)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .build()

        NotificationManagerCompat.from(context).notify(CALL_ID, notification)
    }

    fun ongoingCall(context: Context, peer: String): Notification {
        val open = PendingIntent.getActivity(
            context, 2003, Intent(context, CallActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(context, CH_CALLS)
            .setSmallIcon(R.drawable.ic_sec_notify)
            .setContentTitle(peer)
            .setContentText("In call")
            .setContentIntent(open)
            .setCategory(NotificationCompat.CATEGORY_CALL)
            .setOngoing(true)
            .setSilent(true)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .build()
    }

    fun cancelCall(context: Context) {
        NotificationManagerCompat.from(context).cancel(CALL_ID)
    }

    fun cancelMessage(context: Context, peer: String) {
        NotificationManagerCompat.from(context).cancel(peer.hashCode())
    }
}
