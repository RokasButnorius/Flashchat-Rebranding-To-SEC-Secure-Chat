package com.example.sec.bg

import java.util.concurrent.CopyOnWriteArrayList

/**
 * Python calls this directly through Chaquopy the moment an event happens,
 * so the background service never has to poll the interpreter.
 */
object Bridge {
    fun interface Listener {
        fun onEvent(json: String)
    }

    private val listeners = CopyOnWriteArrayList<Listener>()

    @JvmStatic
    fun push(json: String) {
        for (listener in listeners) {
            try {
                listener.onEvent(json)
            } catch (_: Throwable) {
            }
        }
    }

    fun add(listener: Listener) {
        if (!listeners.contains(listener)) listeners.add(listener)
    }

    fun remove(listener: Listener) {
        listeners.remove(listener)
    }
}
