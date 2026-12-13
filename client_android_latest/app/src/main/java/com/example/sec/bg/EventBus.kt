package com.example.sec.bg

import com.example.sec.data.Engine
import org.json.JSONObject
import java.util.concurrent.CopyOnWriteArrayList

/** Fan-out for events pushed by the Python core. */
object EventBus : Bridge.Listener {
    private val listeners = CopyOnWriteArrayList<(JSONObject) -> Unit>()

    @Volatile
    private var started = false

    fun ensureStarted() {
        if (started) return
        started = true
        Bridge.add(this)
    }

    fun add(listener: (JSONObject) -> Unit) {
        if (!listeners.contains(listener)) listeners.add(listener)
    }

    fun remove(listener: (JSONObject) -> Unit) {
        listeners.remove(listener)
    }

    override fun onEvent(json: String) {
        val parsed = runCatching { JSONObject(json) }.getOrNull() ?: return
        deliver(parsed)
    }

    private fun deliver(event: JSONObject) {
        for (listener in listeners) {
            try {
                listener(event)
            } catch (_: Throwable) {
            }
        }
    }
}

/** What the UI is currently showing, so notifications can stay quiet. */
object AppVisibility {
    @Volatile
    var resumed: Boolean = false

    @Volatile
    var openPeer: String? = null

    @Volatile
    var callActive: Boolean = false

    fun showing(peer: String): Boolean = resumed && openPeer == peer
}
