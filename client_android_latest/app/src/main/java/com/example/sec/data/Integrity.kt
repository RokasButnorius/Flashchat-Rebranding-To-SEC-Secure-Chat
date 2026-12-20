package com.example.sec.data

import android.content.Context
import com.scottyab.rootbeer.RootBeer

/** Quick device-integrity check run once at startup. */
object Integrity {
    fun check(context: Context): Pair<Boolean, String> {
        return try {
            val beer = RootBeer(context)
            if (beer.isRooted) {
                true to "This phone appears to be rooted. Root access lets other apps read " +
                    "SEC's memory and encryption keys."
            } else {
                false to ""
            }
        } catch (_: Throwable) {
            false to ""
        }
    }
}
