package com.example.sec.bg

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import com.example.sec.data.Engine
import kotlin.concurrent.thread

/** Notification actions: answering or declining without opening the app. */
class CallActionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val peer = intent.getStringExtra("peer") ?: return
        when (intent.action) {
            ACTION_ANSWER -> {
                Notifier.cancelCall(context)
                val call = Intent(context, com.example.sec.calls.CallActivity::class.java)
                    .putExtra(
                        com.example.sec.calls.CallActivity.EXTRA_PEER, peer
                    )
                    .putExtra(
                        com.example.sec.calls.CallActivity.EXTRA_DIRECTION,
                        com.example.sec.calls.CallActivity.DIRECTION_INCOMING,
                    )
                    .putExtra(
                        com.example.sec.calls.CallActivity.EXTRA_OFFER,
                        intent.getStringExtra("offer").orEmpty(),
                    )
                    .putExtra(com.example.sec.calls.CallActivity.EXTRA_AUTO_ACCEPT, true)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                context.startActivity(call)
            }

            ACTION_DECLINE -> {
                Notifier.cancelCall(context)
                thread {
                    runCatching {
                        Engine.configure(context.filesDir.absolutePath)
                        Engine.callSend("end", peer, "{}")
                    }
                }
            }
        }
    }

    companion object {
        const val ACTION_DECLINE = "com.example.sec.DECLINE_CALL"
        const val ACTION_ANSWER = "com.example.sec.ANSWER_CALL"
    }
}
