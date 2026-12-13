package com.example.sec.data

import android.content.Context
import org.json.JSONObject

/** One named backup setup per account, mirroring the desktop client. */
object BackupProfile {
    private const val PREFS = "sec"
    private const val KEY = "backup_profile"

    val intervals = listOf(1, 5, 15, 60, 180, 360, 720, 1440)

    fun label(minutes: Int): String = when (minutes) {
        1 -> "1 minute"
        5 -> "5 minutes"
        15 -> "15 minutes"
        60 -> "1 hour"
        180 -> "3 hours"
        360 -> "6 hours"
        720 -> "12 hours"
        else -> "24 hours"
    }

    data class Profile(
        val name: String,
        val intervalMinutes: Int = 60,
        val enabled: Boolean = false,
        val lastBackup: Long = 0L,
    )

    private fun prefs(context: Context) =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun load(context: Context): Profile? {
        val raw = prefs(context).getString(KEY, null) ?: return null
        return runCatching {
            val obj = JSONObject(raw)
            val name = obj.optString("name")
            if (name.isBlank()) null else Profile(
                name = name,
                intervalMinutes = obj.optInt("interval", 60),
                enabled = obj.optBoolean("enabled", false),
                lastBackup = obj.optLong("last", 0L),
            )
        }.getOrNull()
    }

    fun save(context: Context, profile: Profile) {
        val obj = JSONObject()
            .put("name", profile.name)
            .put("interval", profile.intervalMinutes)
            .put("enabled", profile.enabled)
            .put("last", profile.lastBackup)
        prefs(context).edit().putString(KEY, obj.toString()).apply()
    }

    fun clear(context: Context) {
        prefs(context).edit().remove(KEY).apply()
    }
}
