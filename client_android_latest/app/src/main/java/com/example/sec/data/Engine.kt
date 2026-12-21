package com.example.sec.data

import com.chaquo.python.PyObject
import com.chaquo.python.Python
import org.json.JSONArray
import org.json.JSONObject

/**
 * Thin, defensive wrapper around sec/engine.py.
 *
 * Every function here blocks -- call them from Dispatchers.IO, never from the
 * main thread. Python exceptions are converted into failed results so a broken
 * relay connection can't take the UI down.
 */
object Engine {

    private var module: PyObject? = null

    private fun mod(): PyObject =
        module ?: Python.getInstance().getModule("sec.engine").also { module = it }

    /** Python `None` arrives in Kotlin as a null reference, not as "None". */
    private fun PyObject.string(key: String): String? {
        val value: PyObject? = callAttr("__getitem__", key)
            ?: return null
        val text = value.toString()
        return if (text.isEmpty() || text == "None") null else text
    }

    /** Where the vault/keys live. Called once, before anything else. */
    fun configure(filesDir: String) {
        runCatching { mod().callAttr("configure", filesDir) }
    }

    fun warmUp(): String = runCatching {
        val result = mod().callAttr("warm_up")
        if (result.callAttr("__getitem__", "ok").toBoolean()) {
            result.string("version") ?: "core"
        } else {
            "core unavailable: ${result.string("error")}"
        }
    }.getOrElse { "core unavailable: ${it.message}" }

    fun version(): String = runCatching { mod().callAttr("version").toString() }
        .getOrElse { "core unavailable" }

    fun relayUrl(): String = runCatching { mod().callAttr("relay_url").toString() }
        .getOrElse { "" }

    fun avatars(): List<String> = runCatching {
        mod().callAttr("avatars").asList().map { it.toString() }
    }.getOrElse { listOf("default") }

    fun changePassword(oldPassword: String, newPassword: String): Result<Unit> = call {
        mod().callAttr("change_password", oldPassword, newPassword)
    }

    fun makeRecoveryKey(): String? = try {
        val result = mod().callAttr("make_recovery_key")
        if (result.callAttr("__getitem__", "ok").toBoolean()) {
            result.callAttr("__getitem__", "phrase").toString().orEmpty()
        } else {
            null
        }
    } catch (t: Throwable) {
        null
    }

    fun twoStepPhrase(): String = try {
        val result = mod().callAttr("two_step_phrase")
        result.callAttr("__getitem__", "phrase").toString().orEmpty()
    } catch (t: Throwable) {
        ""
    }

    fun recoverTwoStep(user: String, phrase: String, password: String): Result<Unit> = call {
        mod().callAttr("recover_two_step", user, phrase, password)
    }

    fun importBackupFile(json: String, password: String): String? = try {
        val result = mod().callAttr("import_data_with_password", json, password)
        if (result.callAttr("__getitem__", "ok").toBoolean()) {
            result.callAttr("__getitem__", "user_id").toString().orEmpty().ifBlank { null }
        } else {
            null
        }
    } catch (t: Throwable) {
        null
    }

    fun importDataWithPassword(json: String, password: String): Result<Unit> = call {
        mod().callAttr("import_data_with_password", json, password)
    }

    fun recoveryPhrase(): String = try {
        val result = mod().callAttr("recovery_phrase")
        result.callAttr("__getitem__", "phrase").toString().orEmpty()
    } catch (t: Throwable) {
        ""
    }

    fun recoverAccount(user: String, phrase: String, password: String): Result<Unit> = call {
        mod().callAttr("recover_account", user, phrase, password)
    }

    fun login(
        userId: String,
        passphrase: String,
        anonymous: Boolean,
        remember: Boolean,
        createAccount: Boolean,
    ): LoginResult = try {
        val result = mod().callAttr("login", userId, passphrase, anonymous, remember, createAccount)
        val ok = result.callAttr("__getitem__", "ok").toBoolean()
        LoginResult(
            ok = ok,
            userId = result.string("user_id") ?: userId,
            error = result.string("error"),
        )
    } catch (t: Throwable) {
        LoginResult(false, userId, t.message ?: t.javaClass.simpleName)
    }

    fun autoLogin(userId: String): LoginResult = try {
        val result = mod().callAttr("auto_login", userId)
        val ok = result.callAttr("__getitem__", "ok").toBoolean()
        LoginResult(
            ok = ok,
            userId = result.string("user_id") ?: userId,
            error = result.string("error"),
        )
    } catch (t: Throwable) {
        LoginResult(false, userId, t.message ?: t.javaClass.simpleName)
    }

    fun logout() {
        runCatching { mod().callAttr("logout") }
    }

    fun pollEvents(): List<JSONObject> = try {
        val raw = mod().callAttr("poll_events").toString()
        if (raw.isBlank() || raw == "[]") {
            emptyList()
        } else {
            val array = JSONArray(raw)
            (0 until array.length()).mapNotNull { array.optJSONObject(it) }
        }
    } catch (t: Throwable) {
        emptyList()
    }

    fun sendMessage(peer: String, text: String): Result<Unit> = call {
        mod().callAttr("send_message", peer, text)
    }

    fun searchUsers(query: String): Result<Unit> = call {
        mod().callAttr("search_users", query)
    }

    fun addContact(userId: String): Result<Unit> = call {
        mod().callAttr("add_contact", userId)
    }

    fun acceptFriendRequest(userId: String): Result<Unit> = call {
        mod().callAttr("accept_friend_request", userId)
    }

    fun declineFriendRequest(userId: String): Result<Unit> = call {
        mod().callAttr("decline_friend_request", userId)
    }

    fun lanSyncNow(): Int = try {
        val result = mod().callAttr("lan_sync_now")
        if (result.callAttr("__getitem__", "ok").toBoolean()) {
            result.callAttr("__getitem__", "added").toInt()
        } else {
            0
        }
    } catch (t: Throwable) {
        0
    }

    fun listContacts(): Result<Unit> = call {
        mod().callAttr("list_contacts")
    }

    fun updateProfile(bio: String?, avatarId: String?): Result<Unit> = call {
        mod().callAttr("update_profile", bio, avatarId)
    }

    fun setAvatarImage(path: String): Result<Unit> = call {
        mod().callAttr("set_avatar_image", path)
    }

    fun removeAvatarImage(): Result<Unit> = call {
        mod().callAttr("remove_avatar_image")
    }

    fun cachedAvatars(): Map<String, String> = try {
        val raw = mod().callAttr("cached_avatars").toString()
        val obj = JSONObject(raw)
        obj.keys().asSequence().associateWith { obj.optString(it) }
    } catch (t: Throwable) {
        emptyMap()
    }

    fun removeContact(userId: String): Result<Unit> = call {
        mod().callAttr("remove_contact", userId)
    }

    fun saveHistory(json: String): Result<Unit> = call {
        mod().callAttr("save_history", json)
    }

    fun loadHistory(): String? = try {
        val result = mod().callAttr("load_history")
        if (result.callAttr("__getitem__", "ok").toBoolean()) result.string("json") else null
    } catch (t: Throwable) {
        null
    }

    fun mergeHistory(blob: String): Result<Unit> = call {
        mod().callAttr("merge_history", blob)
    }

    fun historyBlob(): String? = try {
        val result = mod().callAttr("history_blob")
        if (result.callAttr("__getitem__", "ok").toBoolean()) result.string("blob") else null
    } catch (t: Throwable) {
        null
    }

    fun restoreHistory(blob: String): String? = try {
        val result = mod().callAttr("restore_history", blob)
        if (result.callAttr("__getitem__", "ok").toBoolean()) result.string("json") else null
    } catch (t: Throwable) {
        null
    }

    fun wipeLocalData(): Result<Unit> = call {
        mod().callAttr("wipe_local_data")
    }

    /** JSON backup of this account's local encrypted files, or null. */
    fun exportData(): String? = try {
        val result = mod().callAttr("export_data")
        if (result.callAttr("__getitem__", "ok").toBoolean()) {
            result.string("json")
        } else {
            null
        }
    } catch (t: Throwable) {
        null
    }

    fun importData(json: String): String? = try {
        val result = mod().callAttr("import_data", json)
        if (result.callAttr("__getitem__", "ok").toBoolean()) {
            null
        } else {
            result.string("error") ?: "could not import that backup"
        }
    } catch (t: Throwable) {
        t.message ?: "could not import that backup"
    }

    // ---------- calls ----------

    fun isLoggedIn(): Boolean = try {
        mod().callAttr("is_logged_in").toBoolean()
    } catch (t: Throwable) {
        false
    }

    fun getUserId(): String? = try {
        val value = mod().callAttr("get_user_id").toString()
        if (value.isEmpty() || value == "None") null else value
    } catch (t: Throwable) {
        null
    }

    fun callSend(kind: String, peer: String, payload: String): Boolean = try {
        val result = mod().callAttr("call_send", kind, peer, payload)
        result.callAttr("__getitem__", "ok").toBoolean()
    } catch (t: Throwable) {
        false
    }

    /** Returns the Ed25519 signature for the SDP's DTLS fingerprint, or null. */
    fun signSdp(sdp: String): String? = try {
        val result = mod().callAttr("sign_sdp", sdp)
        if (result.callAttr("__getitem__", "ok").toBoolean()) {
            result.string("signature")
        } else {
            null
        }
    } catch (t: Throwable) {
        null
    }

    /** Returns null when the peer's fingerprint signature checks out. */
    fun verifySdp(peer: String, sdp: String, signature: String): String? = try {
        val result = mod().callAttr("verify_sdp", peer, sdp, signature)
        if (result.callAttr("__getitem__", "ok").toBoolean()) {
            null
        } else {
            result.string("error") ?: "the call could not be verified"
        }
    } catch (t: Throwable) {
        t.message ?: "the call could not be verified"
    }

    /** Python helpers return {"ok": bool, "error": str|None}. */
    private inline fun call(block: () -> PyObject): Result<Unit> = try {
        val result = block()
        val ok = result.callAttr("__getitem__", "ok").toBoolean()
        if (ok) {
            Result.success(Unit)
        } else {
            Result.failure(IllegalStateException(result.string("error") ?: "unknown error"))
        }
    } catch (t: Throwable) {
        Result.failure(t)
    }
}
