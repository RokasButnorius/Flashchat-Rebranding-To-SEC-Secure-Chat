package com.example.sec.data

import android.content.SharedPreferences
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshots.SnapshotStateList
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.max

enum class Route { Splash, Login, Chats, Chat, Settings }

/**
 * All UI state + the glue between Compose and the Python core.
 * Every Python call runs on Dispatchers.IO; state is only touched on main.
 */
class AppState(
    private val scope: CoroutineScope,
    private val prefs: SharedPreferences,
    private val filesDir: String,
    private val appContext: android.content.Context,
) {
    var route by mutableStateOf(Route.Splash)
        private set

    var userId by mutableStateOf("")
        private set

    var anonymous by mutableStateOf(false)
        private set

    var connected by mutableStateOf(false)
        private set

    var restoring by mutableStateOf(true)
        private set

    var prefillUser by mutableStateOf("")
        private set

    var myBioSaved by mutableStateOf(false)
        private set

    var busy by mutableStateOf(false)
        private set

    var status by mutableStateOf("")
        private set

    var statusIsError by mutableStateOf(false)
        private set

    var peerId by mutableStateOf<String?>(null)
        private set

    var searchQuery by mutableStateOf("")
        private set

    var searchResults by mutableStateOf<List<Contact>>(emptyList())
        private set

    var searching by mutableStateOf(false)
        private set

    var notice by mutableStateOf<String?>(null)
        private set

    var version by mutableStateOf("")
        private set

    var relay by mutableStateOf("")
        private set

    var avatarIds by mutableStateOf(listOf("default"))
        private set

    var bio by mutableStateOf("")
        private set

    var avatarId by mutableStateOf("default")
        private set

    var backupProfile by mutableStateOf<BackupProfile.Profile?>(null)
        private set

    var dropboxConnected by mutableStateOf(false)
        private set

    var dropboxEmail by mutableStateOf("")
        private set

    var dropboxBusy by mutableStateOf(false)
        private set

    var dropboxStatus by mutableStateOf("")
        private set

    var dropboxLoginBusy by mutableStateOf(false)
        private set

    var dropboxLoginStatus by mutableStateOf("")
        private set

    var deviceRooted by mutableStateOf(false)
        private set

    var deviceWarning by mutableStateOf("")
        private set

    var pendingRecovery by mutableStateOf<String?>(null)
        private set

    var pendingTwoStep by mutableStateOf<String?>(null)
        private set

    var resetPrompt by mutableStateOf<String?>(null)
        private set

    fun dismissResetPrompt() {
        prefs.edit().putBoolean("reset_seen_v1", true).apply()
        resetPrompt = null
    }

    fun finishReset() {
        scope.launch {
            prefs.edit().putBoolean("reset_seen_v1", true).apply()
            withContext(Dispatchers.IO) {
                runCatching { }
                runCatching { Engine.logout() }
                runCatching { Engine.wipeLocalData() }
            }
            resetPrompt = null
            userId = ""
            connected = false
            anonymous = false
            route = Route.Login
            notify("Fresh start - sign up with a new account")
        }
    }

    fun clearPendingRecovery() {
        pendingRecovery = null
        pendingTwoStep = null
    }

    fun importBackup(json: String, password: String) {
        scope.launch {
            val restored = withContext(Dispatchers.IO) {
                Engine.configure(filesDir)
                Engine.importBackupFile(json, password)
            }
            if (restored.isNullOrBlank()) {
                notify("Could not open that backup (wrong password or damaged file)")
            } else {
                markRestored(restored)
            }
        }
    }

    fun markRestored(name: String) {
        prefillUser = name
        prefs.edit().putString("last_user", name).apply()
        notify("Account restored - sign in with your password")
    }

    fun recoverTwoStep(user: String, phrase: String, password: String) {
        if (busy) return
        busy = true
        status = ""
        statusIsError = false
        scope.launch {
            val result = withContext(Dispatchers.IO) {
                Engine.configure(filesDir)
                Engine.recoverTwoStep(user.trim(), phrase, password)
            }
            busy = false
            if (result.isSuccess) {
                notify("Password reset. Sign in with your new password.")
            } else {
                status = friendly(result.exceptionOrNull()?.message)
                statusIsError = true
            }
        }
    }

    fun changePassword(current: String, replacement: String) {
        scope.launch {
            val result = withContext(Dispatchers.IO) {
                Engine.changePassword(current, replacement)
            }
            notify(
                if (result.isSuccess) "Password changed"
                else friendly(result.exceptionOrNull()?.message)
            )
        }
    }

    fun generateRecoveryKey() {
        scope.launch {
            val phrase = withContext(Dispatchers.IO) { Engine.makeRecoveryKey() }
            if (phrase.isNullOrBlank()) {
                notify("Could not create a recovery key")
            } else {
                pendingRecovery = phrase
            }
        }
    }

    fun recoverAccount(user: String, phrase: String, password: String) {
        if (busy) return
        busy = true
        status = ""
        statusIsError = false
        scope.launch {
            val result = withContext(Dispatchers.IO) {
                Engine.configure(filesDir)
                Engine.recoverAccount(user.trim(), phrase, password)
            }
            busy = false
            if (result.isSuccess) {
                notify("Password reset. Sign in with your new password.")
            } else {
                status = friendly(result.exceptionOrNull()?.message)
                statusIsError = true
            }
        }
    }

    private var backupTicker: Job? = null
    private var syncSoonJob: Job? = null
    private var profileTicker: Job? = null

    var incomingRequests by mutableStateOf(listOf<String>())
        private set
    var outgoingRequests by mutableStateOf(listOf<String>())
        private set

    private var dropboxCursor: String? = null
    private val seenHistoryRevs = HashMap<String, String>()
    private var lastHistoryHash: String = ""
    private var lastAccountHash: String = ""

    private val syncDeviceId: String
        get() {
            val existing = prefs.getString("sync_device", null)
            if (!existing.isNullOrBlank()) return existing
            val fresh = java.util.UUID.randomUUID().toString().take(8)
            prefs.edit().putString("sync_device", fresh).apply()
            return fresh
        }

    init {
        backupProfile = BackupProfile.load(appContext)
        dropboxConnected = DropboxBackup.isLinked(appContext)
        dropboxEmail = DropboxBackup.email(appContext)
        dropboxCursor = DropboxBackup.savedCursor(appContext)
        lastHistoryHash = prefs.getString("last_history_hash", "") ?: ""
        lastAccountHash = prefs.getString("last_account_hash", "") ?: ""
    }

    fun createBackupProfile(name: String) {
        val clean = name.trim().ifBlank { "$userId Dropbox" }
        val profile = BackupProfile.Profile(name = clean)
        BackupProfile.save(appContext, profile)
        backupProfile = profile
    }

    fun setBackupEnabled(enabled: Boolean) {
        val profile = backupProfile
        val updated = (profile ?: BackupProfile.Profile(name = "${userId.ifBlank { "My" }} Dropbox"))
            .copy(enabled = enabled)
        BackupProfile.save(appContext, updated)
        backupProfile = updated
        restartBackupTicker()
    }

    fun setBackupInterval(minutes: Int) {
        val profile = backupProfile ?: return
        val updated = profile.copy(intervalMinutes = minutes)
        BackupProfile.save(appContext, updated)
        backupProfile = updated
        restartBackupTicker()
    }

    fun deleteBackupProfile() {
        backupTicker?.cancel()
        backupTicker = null
        BackupProfile.clear(appContext)
        backupProfile = null
        notify("Backup profile removed")
    }

    fun onConnectionChanged(isConnected: Boolean) {
        if (!isConnected) {
            backupTicker?.cancel()
            backupTicker = null
            syncSoonJob?.cancel()
            syncSoonJob = null
            profileTicker?.cancel()
            profileTicker = null
        } else if (dropboxConnected) {
            restartBackupTicker()
            requestSyncSoon()
            startProfileTicker()
        } else {
            startProfileTicker()
        }
    }

    private fun startProfileTicker() {
        profileTicker?.cancel()
        profileTicker = scope.launch {
            while (true) {
                if (connected && !anonymous && userId.isNotBlank()) {
                    withContext(Dispatchers.IO) {
                        runCatching { Engine.listContacts() }
                    }
                }
                delay(10_000)
            }
        }
    }

    private fun cloudSafe(value: String): String =
        value.filter { it.isLetterOrDigit() || it == '-' || it == '_' || it == '.' }.ifBlank { "user" }

    private fun ensureBackupProfile(enabled: Boolean = true) {
        val current = backupProfile
        val profile = if (current == null) {
            BackupProfile.Profile(name = "${userId.ifBlank { "My" }} Dropbox", enabled = enabled)
        } else current.copy(enabled = enabled)
        BackupProfile.save(appContext, profile)
        backupProfile = profile
    }

    private fun restartBackupTicker() {
        backupTicker?.cancel()
        backupTicker = null
        val profile = backupProfile ?: return
        if (!profile.enabled || !dropboxConnected || anonymous || !connected) return
        backupTicker = scope.launch {
            while (true) {
                // Fixed 10 second sync; not user configurable.
                delay(10_000)
                if (!dropboxConnected || anonymous || !connected) break
                if (backupProfile?.enabled != true) break
                runCloudBackup(silent = true)
            }
        }
    }

    private fun requestSyncSoon(delayMs: Long = 2500) {
        if (!connected || anonymous || !dropboxConnected) return
        if (backupProfile?.enabled != true) return
        if (syncSoonJob?.isActive == true) return
        syncSoonJob = scope.launch {
            delay(delayMs)
            if (!connected || anonymous || !dropboxConnected) return@launch
            if (backupProfile?.enabled != true) return@launch
            runCloudBackup(silent = true)
        }
    }

    fun dropboxConnect() {
        if (dropboxBusy) return
        dropboxBusy = true
        dropboxStatus = "Opening Dropbox sign-in in your browser..."
        scope.launch {
            val result = withContext(Dispatchers.IO) {
                runCatching { DropboxBackup.connect(appContext) }
            }
            dropboxBusy = false
            result.onSuccess { mail ->
                dropboxConnected = true
                dropboxEmail = mail
                dropboxStatus = if (mail.isNotBlank()) "Connected as $mail" else "Connected"
                ensureBackupProfile(enabled = true)
                dropboxCursor = null
                DropboxBackup.resetCursor(appContext)
                seenHistoryRevs.clear()
                lastHistoryHash = ""
                lastAccountHash = ""
                prefs.edit().remove("last_history_hash").remove("last_account_hash").apply()
                restartBackupTicker()
                requestSyncSoon()
                notify("Dropbox connected")
            }.onFailure { err ->
                dropboxStatus = "Could not connect: ${err.message ?: "error"}"
                notify("Could not connect Dropbox")
            }
        }
    }

    fun dropboxDisconnect() {
        DropboxBackup.disconnect(appContext)
        dropboxConnected = false
        dropboxEmail = ""
        dropboxStatus = "Disconnected"
        backupTicker?.cancel()
        backupTicker = null
        dropboxCursor = null
        seenHistoryRevs.clear()
        lastHistoryHash = ""
        lastAccountHash = ""
        prefs.edit().remove("last_history_hash").remove("last_account_hash").apply()
        backupProfile?.let { p ->
            val updated = p.copy(enabled = false)
            BackupProfile.save(appContext, updated)
            backupProfile = updated
        }
        notify("Dropbox disconnected")
    }

    fun restoreFromDropboxAtLogin(
        username: String,
        password: String,
        onRestored: (String) -> Unit,
    ) {
        val clean = username.trim()
        if (clean.isBlank()) {
            dropboxLoginStatus = "Enter your username first."
            return
        }
        if (password.isBlank()) {
            dropboxLoginStatus = "Enter the password this account had."
            return
        }
        if (dropboxLoginBusy) return
        dropboxLoginBusy = true
        dropboxLoginStatus = "Connecting to Dropbox..."
        scope.launch {
            val result = withContext(Dispatchers.IO) {
                runCatching {
                    Engine.configure(filesDir)
                    val mail = DropboxBackup.connect(appContext, reuseExisting = true)
                    val safe = cloudSafe(clean)
                    val json = DropboxBackup.downloadNamed(appContext, "sec-account-$safe.json")
                        ?: throw RuntimeException("No Dropbox backup found for $clean")
                    val restored = Engine.importBackupFile(json, password)
                        ?: throw RuntimeException("Wrong password for that backup, or the file is damaged")
                    Triple(restored, safe, mail)
                }
            }
            dropboxLoginBusy = false
            result.onSuccess { (restored, _, mail) ->
                dropboxConnected = true
                dropboxEmail = mail
                dropboxStatus = if (mail.isNotBlank()) "Connected as $mail" else "Connected"
                ensureBackupProfile(enabled = true)
                dropboxLoginStatus = ""
                markRestored(restored)
                onRestored(restored)
            }.onFailure { err ->
                dropboxLoginStatus = "Restore failed: ${err.message ?: "error"}"
            }
        }
    }

    fun clearLoginRestoreStatus() {
        dropboxLoginStatus = ""
    }

    fun syncNow(silent: Boolean = false) {
        runCloudBackup(silent = silent)
    }

    fun backupNow() {
        runCloudBackup(silent = false)
    }

    private fun sha256Hex(text: String): String {
        val md = java.security.MessageDigest.getInstance("SHA-256")
        return md.digest(text.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }
    }

    private fun runCloudBackup(silent: Boolean) {
        if (anonymous) {
            if (!silent) notify("Anonymous mode has nothing to back up")
            return
        }
        if (!dropboxConnected) {
            if (!silent) notify("Connect Dropbox first")
            return
        }
        if (dropboxBusy) return
        dropboxBusy = true
        if (!silent) dropboxStatus = "Syncing..."
        var lanCount = 0
        scope.launch {
            val result = withContext(Dispatchers.IO) {
                runCatching {
                    // 1) Fast path: encrypted direct exchange with devices of
                    // this account on the same network.
                    val lanAdded = runCatching { Engine.lanSyncNow() }.getOrDefault(0)
                    lanCount = lanAdded
                    if (lanAdded > 0) {
                        val mergedJson = Engine.loadHistory()
                        if (!mergedJson.isNullOrBlank()) {
                            withContext(Dispatchers.Main) { hydrateHistory(mergedJson) }
                        }
                    }
                    val safe = cloudSafe(userId)
                    val prefix = "sec-history-$safe-"
                    val ownName = prefix + syncDeviceId + ".json"
                    // 2) Incremental Dropbox poll: one list call, only changed
                    // history files are downloaded.
                    val polled = DropboxBackup.pollChanges(appContext, dropboxCursor)
                    val entries = polled.first
                    val newCursor = polled.second
                    var mergedDevices = 0
                    var unreadable = 0
                    var newMessages = 0
                    for (entry in entries) {
                        val name = entry.optString("name")
                        if (!name.startsWith(prefix) || name == ownName) continue
                        if (entry.optString(".tag") == "deleted") {
                            seenHistoryRevs.remove(name)
                            continue
                        }
                        val rev = entry.optString("rev").ifBlank { entry.optString("content_hash") }
                        if (seenHistoryRevs[name] == rev) continue
                        val blob = DropboxBackup.downloadOne(appContext, name) ?: continue
                        seenHistoryRevs[name] = rev
                        val r = Engine.mergeHistory(blob)
                        if (r.isSuccess) {
                            mergedDevices++
                            val mergedJson = Engine.loadHistory()
                            if (!mergedJson.isNullOrBlank()) {
                                val before = chats.values.sumOf { it.size }
                                withContext(Dispatchers.Main) { hydrateHistory(mergedJson) }
                                newMessages += max(0, chats.values.sumOf { it.size } - before)
                            }
                        } else {
                            unreadable++
                        }
                    }
                    if (newCursor.isNotBlank()) {
                        dropboxCursor = newCursor
                        DropboxBackup.saveCursor(appContext, newCursor)
                    }
                    val historyJson = withContext(Dispatchers.Main) { chatsJson() }
                    Engine.saveHistory(historyJson)
                    val blob = Engine.historyBlob()
                    if (!blob.isNullOrBlank()) {
                        val h = sha256Hex(blob)
                        if (h != lastHistoryHash) {
                            DropboxBackup.upload(appContext, ownName, blob)
                            lastHistoryHash = h
                            prefs.edit().putString("last_history_hash", h).apply()
                        }
                    }
                    val account = Engine.exportData()
                        ?: throw RuntimeException("could not build the account backup")
                    val ah = sha256Hex(account)
                    if (ah != lastAccountHash) {
                        DropboxBackup.upload(appContext, "sec-account-$safe.json", account)
                        lastAccountHash = ah
                        prefs.edit().putString("last_account_hash", ah).apply()
                    }
                    Triple(mergedDevices, unreadable, newMessages)
                }
            }
            dropboxBusy = false
            result.onSuccess { (devices, unreadable, newMessages) ->
                val now = System.currentTimeMillis()
                backupProfile?.let { p ->
                    val updated = p.copy(lastBackup = now)
                    BackupProfile.save(appContext, updated)
                    backupProfile = updated
                }
                val clock = android.text.format.DateFormat.format("HH:mm", now)
                val syncPart = when {
                    devices > 0 && newMessages > 0 ->
                        "Pulled $newMessages new message${if (newMessages == 1) "" else "s"} from $devices device${if (devices == 1) "" else "s"}"
                    devices > 0 ->
                        "Up to date with $devices other device${if (devices == 1) "" else "s"}"
                    unreadable > 0 ->
                        "Couldn't read history from $unreadable device${if (unreadable == 1) "" else "s"}"
                    lanCount > 0 ->
                        "Synced from a device on your network"
                    else -> "Up to date"
                }
                dropboxStatus = "$syncPart · backed up at $clock"
                if (!silent) notify("Synced and backed up to Dropbox")
            }.onFailure { err ->
                dropboxStatus = "Sync failed: ${err.message ?: "error"}"
                if (!silent) notify("Dropbox sync failed")
            }
        }
    }

    data class Banner(val text: String, val kind: String, val sticky: Boolean)

    var banner by mutableStateOf<Banner?>(null)
        private set

    private var bannerJob: Job? = null

    fun showBanner(text: String, kind: String = "info", seconds: Int = 10, sticky: Boolean = false) {
        if (text.isBlank()) return
        banner = Banner(text, kind, sticky)
        bannerJob?.cancel()
        if (!sticky) {
            bannerJob = scope.launch {
                delay(max(3, seconds) * 1000L)
                if (banner?.text == text) banner = null
            }
        }
    }

    fun dismissBanner() {
        bannerJob?.cancel()
        banner = null
    }

    val contacts = mutableStateMapOf<String, Contact>()
    val chats = mutableStateMapOf<String, SnapshotStateList<Message>>()
    val avatarPaths = mutableStateMapOf<String, String>()
    val friendIds = mutableStateMapOf<String, Boolean>()

    fun isFriend(userId: String): Boolean = friendIds.containsKey(userId)

    private fun loadPictureCaches() {
        for ((user, path) in Engine.cachedAvatars()) avatarPaths[user] = path
    }

    val sortedContacts: List<Contact>
        get() = contacts.values
            .filter { it.userId.lowercase() != userId.lowercase() }
            .sortedWith(
            compareByDescending<Contact> { it.lastTs }
                .thenBy { it.userId.lowercase() }
        )

    private var historySave: Job? = null

    fun conversation(peer: String): List<Message> = chats[peer] ?: emptyList()

    // ------------------------------------------------------------------
    // encrypted local history
    // ------------------------------------------------------------------

    private fun chatsJson(): String {
        // One flat list, same shape the desktop client writes, so either
        // client can open the other's history file.
        val messages = JSONArray()
        for ((peer, list) in chats) {
            for (message in list) {
                messages.put(
                    JSONObject()
                        .put("id", message.id)
                        .put("peer", peer)
                        .put("sender", if (message.mine) userId else peer)
                        .put("text", message.text)
                        .put("mine", message.mine)
                        .put("ts", message.ts)
                        .put("system", message.system)
                )
            }
        }
        return JSONObject()
            .put("version", 2)
            .put("messages", messages)
            .toString()
    }

    private fun hydrateHistory(json: String) {
        val root = runCatching { JSONObject(json) }.getOrNull() ?: return
        val known = chats.values.flatMap { list -> list.map { it.id } }.toHashSet()

        fun ingest(peer: String, item: JSONObject) {
            val text = item.optString("text")
            val rawTs = item.optLong("ts")
            val ts = if (rawTs in 1 until 100_000_000_000L) rawTs * 1000L else rawTs
            val id = item.optString("id").ifBlank { "${ts}_$peer" }
            if (!known.add(id)) return
            val message = Message(
                id = id,
                peer = peer,
                text = text,
                mine = item.optBoolean("mine"),
                ts = ts,
                system = item.optBoolean("system"),
            )
            chats.getOrPut(peer) { mutableStateListOf() }.add(message)
        }

        val flat = root.optJSONArray("messages")
        if (flat != null) {
            for (i in 0 until flat.length()) {
                val item = flat.optJSONObject(i) ?: continue
                val peer = item.optString("peer")
                if (peer.isBlank()) continue
                ingest(peer, item)
            }
        } else {
            for (peer in root.keys()) {
                val array = root.optJSONArray(peer) ?: continue
                for (i in 0 until array.length()) {
                    array.optJSONObject(i)?.let { ingest(peer, it) }
                }
            }
        }

        for (list in chats.values) list.sortBy { it.ts }
        for (list in chats.values) {
            val last = list.lastOrNull() ?: continue
            val existing = contacts[list.first().peer]
            if (existing != null && existing.lastTs < last.ts) {
                contacts[list.first().peer] = existing.copy(
                    lastText = last.text,
                    lastTs = last.ts,
                )
            }
        }
    }

    private fun loadHistory() {
        scope.launch {
            val json = withContext(Dispatchers.IO) { Engine.loadHistory() } ?: return@launch
            if (json.isNotBlank() && json != "{}") hydrateHistory(json)
        }
    }

    private fun scheduleHistorySave() {
        historySave?.cancel()
        historySave = scope.launch {
            delay(600)
            withContext(Dispatchers.IO) { Engine.saveHistory(chatsJson()) }
        }
    }

    fun restoreHistoryBlob(blob: String) {
        scope.launch {
            val json = withContext(Dispatchers.IO) { Engine.restoreHistory(blob) }
            if (json == null) {
                notify("Could not restore those messages")
            } else {
                hydrateHistory(json)
                notify("Messages restored")
            }
        }
    }

    // ------------------------------------------------------------------
    // start-up
    // ------------------------------------------------------------------

    fun bootstrap() {
        scope.launch {
            val saved = prefs.getString("last_user", "").orEmpty()
            prefillUser = saved

            // No saved account: show the form immediately and let Python
            // warm up underneath. Login will wait for it if the user is fast.
            if (saved.isBlank()) {
                restoring = false
                route = Route.Login
            }

            val ready = withContext(Dispatchers.IO) {
                Engine.configure(filesDir)
                Engine.warmUp()
            }
            version = ready
            relay = withContext(Dispatchers.IO) { Engine.relayUrl() }
            avatarIds = withContext(Dispatchers.IO) { Engine.avatars() }
            val integrity = withContext(Dispatchers.IO) { Integrity.check(appContext) }
            deviceRooted = integrity.first
            deviceWarning = integrity.second
            if (deviceRooted) notify("Warning: this phone appears to be rooted")

            if (saved.isBlank()) return@launch

            // A boot-started background service may already hold the session.
            val already = withContext(Dispatchers.IO) {
                Engine.isLoggedIn() && Engine.getUserId().orEmpty() == saved
            }
            if (already) {
                userId = saved
                connected = true
                route = Route.Chats
                restoring = false
                loadPictureCaches()
                loadHistory()
                scope.launch {
                    withContext(Dispatchers.IO) {
                        Engine.listContacts()
                    }
                }
                notify("Welcome back, $saved")
                return@launch
            }

            val attempt = withContext(Dispatchers.IO) { Engine.autoLogin(saved) }
            if (attempt.ok) {
                userId = saved
                connected = true
                route = Route.Chats
                restoring = false
                loadPictureCaches()
                loadHistory()
                notify("Welcome back, $saved")
                return@launch
            }
            restoring = false
            route = Route.Login
            notify("Sign in again on this phone - your saved sign-in expired.")
        }
    }

    // ------------------------------------------------------------------
    // auth
    // ------------------------------------------------------------------

    fun login(
        user: String,
        passphrase: String,
        isAnonymous: Boolean,
        remember: Boolean,
        createAccount: Boolean,
    ) {
        if (busy) return
        val name = user.trim()
        if (name.isBlank()) {
            status = "Pick a username first."
            statusIsError = true
            return
        }
        if (!isAnonymous && passphrase.isBlank()) {
            status = "Enter your password."
            statusIsError = true
            return
        }
        busy = true
        status = ""
        statusIsError = false
        scope.launch {
            val result = withContext(Dispatchers.IO) {
                Engine.configure(filesDir)
                Engine.login(name, passphrase, isAnonymous, remember && !isAnonymous, createAccount)
            }
            busy = false
            if (result.ok) {
                if (createAccount && !isAnonymous) {
                    pendingRecovery = runCatching { Engine.recoveryPhrase() }.getOrDefault("")
                    pendingTwoStep = runCatching { Engine.twoStepPhrase() }.getOrDefault("")
                }
                userId = result.userId.ifBlank { name }
                anonymous = isAnonymous
                connected = true
                prefs.edit().putString("last_user", userId).apply()
                route = Route.Chats
                loadPictureCaches()
                loadHistory()
            } else {
                statusIsError = true
                status = friendly(result.error)
            }
        }
    }

    fun signOut() {
        scope.launch {
            withContext(Dispatchers.IO) { Engine.logout() }
            contacts.clear()
            chats.clear()
            avatarPaths.clear()
            friendIds.clear()
            peerId = null
            connected = false
            anonymous = false
            userId = ""
            searchQuery = ""
            searchResults = emptyList()
            bio = ""
            avatarId = "default"
            status = ""
            statusIsError = false
            route = Route.Login
        }
    }

    fun deleteLocalAccount() {
        scope.launch {
            withContext(Dispatchers.IO) { Engine.wipeLocalData() }
            withContext(Dispatchers.IO) { Engine.logout() }
            contacts.clear()
            chats.clear()
            avatarPaths.clear()
            friendIds.clear()
            prefs.edit().remove("last_user").apply()
            peerId = null
            connected = false
            anonymous = false
            userId = ""
            searchQuery = ""
            searchResults = emptyList()
            bio = ""
            avatarId = "default"
            status = ""
            statusIsError = false
            route = Route.Login
            notify("Account data deleted from this device")
        }
    }

    fun afterImport() {
        signOut()
        notify("Backup imported â€” sign in with that account")
    }

    // ------------------------------------------------------------------
    // navigation
    // ------------------------------------------------------------------

    fun openChat(peer: String) {
        peerId = peer
        if (!contacts.containsKey(peer)) {
            contacts[peer] = Contact(peer)
        }
        searchQuery = ""
        searchResults = emptyList()
        route = Route.Chat
    }

    fun openChats() {
        peerId = null
        route = Route.Chats
    }

    fun openSettings() {
        if (contacts[userId] != null) {
            bio = contacts[userId]?.bio.orEmpty()
            avatarId = contacts[userId]?.avatarId ?: "default"
        }
        route = Route.Settings
    }

    fun back() {
        when (route) {
            Route.Chat, Route.Settings -> openChats()
            else -> Unit
        }
    }

    // ------------------------------------------------------------------
    // messaging
    // ------------------------------------------------------------------

    fun send(text: String) {
        val peer = peerId ?: return
        val body = text.trim()
        if (body.isEmpty()) return
        if (!isFriend(peer)) {
            addMessage(peer, NOT_FRIEND_MSG, mine = false, ts = System.currentTimeMillis(), system = true)
            notify(NOT_FRIEND_MSG)
            return
        }
        scope.launch {
            val result = withContext(Dispatchers.IO) { Engine.sendMessage(peer, body) }
            if (result.isFailure) {
                addMessage(
                    peer = peer,
                    text = "Not delivered â€” ${friendly(result.exceptionOrNull()?.message)}",
                    mine = false,
                    ts = System.currentTimeMillis(),
                    system = true,
                )
            }
        }
    }

    // ------------------------------------------------------------------
    // contacts / search
    // ------------------------------------------------------------------

    fun updateSearch(query: String) {
        searchQuery = query
        if (query.trim().length < 2) {
            searchResults = emptyList()
            searching = false
        }
    }

    fun runSearch(query: String) {
        val q = query.trim()
        if (q.length < 2) return
        searching = true
        scope.launch {
            val result = withContext(Dispatchers.IO) { Engine.searchUsers(q) }
            if (result.isFailure) {
                searching = false
                notify("Search failed â€” ${friendly(result.exceptionOrNull()?.message)}")
            }
            delay(5000)
            searching = false
        }
    }

    fun addContact(id: String) {
        scope.launch {
            val result = withContext(Dispatchers.IO) { Engine.addContact(id) }
            if (result.isFailure) {
                notify(friendly(result.exceptionOrNull()?.message))
            } else {
                notify("Friend request sent to $id")
            }
        }
    }

    fun acceptFriendRequest(id: String) {
        scope.launch {
            val result = withContext(Dispatchers.IO) { Engine.acceptFriendRequest(id) }
            if (result.isFailure) notify("Could not accept the friend request")
            else notify("You and $id are now friends")
        }
    }

    fun declineFriendRequest(id: String) {
        scope.launch {
            val result = withContext(Dispatchers.IO) { Engine.declineFriendRequest(id) }
            if (result.isFailure) notify("Could not decline the friend request")
        }
    }

    fun dismissSearch() {
        searchQuery = ""
        searchResults = emptyList()
        searching = false
    }

    // ------------------------------------------------------------------
    // profile
    // ------------------------------------------------------------------

    fun updateBio(value: String) {
        bio = value
        myBioSaved = false
    }

    fun setAvatar(id: String) {
        avatarId = id
        myBioSaved = false
    }

    fun saveProfile() {
        scope.launch {
            val result = withContext(Dispatchers.IO) {
                Engine.updateProfile(bio.trim().ifBlank { "" }, avatarId)
            }
            myBioSaved = result.isSuccess
            notify(
                if (result.isSuccess) "Profile saved"
                else "Could not save profile"
            )
        }
    }

    fun setAvatarImage(path: String) {
        scope.launch {
            val result = withContext(Dispatchers.IO) { Engine.setAvatarImage(path) }
            notify(if (result.isSuccess) "Profile photo updated" else "Could not upload the photo")
        }
    }

    fun removeAvatarImage() {
        scope.launch {
            val result = withContext(Dispatchers.IO) { Engine.removeAvatarImage() }
            if (result.isSuccess) {
                avatarPaths.remove(userId)
                notify("Profile photo removed")
            } else {
                notify("Could not remove the photo")
            }
        }
    }


    // ------------------------------------------------------------------
    // events from Python
    // ------------------------------------------------------------------

    fun removeContact(userId: String) {
        scope.launch {
            withContext(Dispatchers.IO) { Engine.removeContact(userId) }
            dropContact(userId)
        }
    }

    fun dropContact(userId: String) {
        contacts.remove(userId)
        friendIds.remove(userId)
        chats.remove(userId)
        avatarPaths.remove(userId)
        if (peerId == userId) peerId = null
    }

    fun handleEvents(events: List<JSONObject>) {
        for (event in events) {
            when (event.optString("kind")) {
                "message" -> {
                    val peer = event.optString("peer")
                    if (peer.isBlank()) continue
                    addMessage(
                        peer = peer,
                        text = event.optString("text"),
                        mine = event.optBoolean("mine"),
                        ts = (event.optDouble("ts", 0.0) * 1000L).toLong()
                            .takeIf { it > 0 } ?: System.currentTimeMillis(),
                    )
                }

                "presence" -> {
                    val user = event.optString("user")
                    val online = event.optBoolean("online")
                    contacts[user]?.let { contacts[user] = it.copy(online = online) }
                }

                "avatar" -> {
                    val user = event.optString("user")
                    val path = event.optString("path")
                    // Only your own picture and accepted friends' pictures are shown.
                    if (user.isNotBlank() && (user == userId || isFriend(user))) {
                        if (path.isBlank()) avatarPaths.remove(user) else avatarPaths[user] = path
                    }
                }

                "contacts" -> {
                    // contacts_list is the authoritative accepted-friend list,
                    // including the valid empty case (all friends removed).
                    val incoming0 = event.optJSONArray("contacts")
                    val freshIds = HashSet<String>()
                    val fresh = HashMap<String, Contact>()
                    for (i in 0 until (incoming0?.length() ?: 0)) {
                        val incoming = incoming0?.optJSONObject(i)?.toContact() ?: continue
                        if (incoming.userId.isBlank()) continue
                        freshIds.add(incoming.userId)
                        val existing = contacts[incoming.userId]
                        fresh[incoming.userId] = incoming.copy(
                            lastText = existing?.lastText ?: incoming.lastText,
                            lastTs = existing?.lastTs ?: incoming.lastTs,
                        )
                    }
                    friendIds.clear()
                    for (id in freshIds) friendIds[id] = true
                    for (id in contacts.keys.toList()) {
                        if (id != userId && id !in freshIds) contacts.remove(id)
                    }
                    for ((id, contact) in fresh) contacts[id] = contact
                    for (id in avatarPaths.keys.toList()) {
                        if (id != userId && id !in freshIds) avatarPaths.remove(id)
                    }
                }

                "contact_added" -> {
                    val contact = event.optJSONObject("contact")?.toContact() ?: continue
                    if (contact.userId.isBlank()) continue
                    friendIds[contact.userId] = true
                    val existing = contacts[contact.userId]
                    contacts[contact.userId] = contact.copy(
                        lastText = existing?.lastText ?: "",
                        lastTs = existing?.lastTs ?: 0L,
                    )
                }

                "contact_removed" -> {
                    val id = event.optString("user")
                    if (id.isNotBlank()) dropContact(id)
                }

                "friend_requests" -> {
                    val inc = event.optJSONArray("incoming")
                    val out = event.optJSONArray("outgoing")
                    incomingRequests = (0 until (inc?.length() ?: 0))
                        .mapNotNull { inc?.optString(it)?.takeIf { s -> s.isNotBlank() } }
                    outgoingRequests = (0 until (out?.length() ?: 0))
                        .mapNotNull { out?.optString(it)?.takeIf { s -> s.isNotBlank() } }
                }

                "friend_event" -> {
                    val kind = event.optString("event")
                    val who = event.optString("user")
                    when (kind) {
                        "request" -> {
                            notify("$who wants to be friends")
                            showBanner("$who sent you a friend request", "info", 12)
                        }
                        "accepted" -> {
                            notify("$who accepted your friend request")
                            showBanner("$who accepted your friend request", "success", 12)
                        }
                        "declined" -> notify("$who declined your friend request")
                    }
                    scope.launch {
                        withContext(Dispatchers.IO) { runCatching { Engine.listContacts() } }
                    }
                }

                "lan_history" -> {
                    val json = event.optString("json")
                    val added = event.optInt("added", 0)
                    if (json.isNotBlank()) hydrateHistory(json)
                    if (added > 0) notify("Synced $added new message${if (added == 1) "" else "s"} from your device")
                }

                "search" -> {
                    val array = event.optJSONArray("results") ?: JSONArray()
                    searchResults = (0 until array.length()).mapNotNull {
                        array.optJSONObject(it)?.toContact()
                    }.filter { it.userId.isNotBlank() && it.userId != userId }
                    searching = false
                }


                "reset_prompt" -> {
                    if (!prefs.getBoolean("reset_seen_v1", false)) {
                        resetPrompt = event.optString("message")
                    }
                }

                "error" -> {
                    val message = event.optString("message")
                    notify(if (message.isNotBlank()) message else friendly(event.optString("reason")))
                }

                "live_notice" -> showBanner(
                    event.optString("message"),
                    event.optString("kind").ifBlank { "info" },
                    event.optInt("duration_sec", 10),
                )

                "send_failed" -> notify("Message not delivered")

                "session" -> if (event.optString("state") == "reset") {
                    val peer = event.optString("peer")
                    notify("Security session with $peer was reset â€” next message re-keys")
                }

                "connected" -> connected = true
            }
        }
    }

    // ------------------------------------------------------------------
    // helpers
    // ------------------------------------------------------------------

    private fun addMessage(
        peer: String,
        text: String,
        mine: Boolean,
        ts: Long,
        system: Boolean = false,
    ) {
        val list = chats.getOrPut(peer) { mutableStateListOf() }
        val id = "${ts}_${mine}_${text.hashCode()}"
        if (list.any { it.id == id }) return
        list.add(Message(id, peer, text, mine, ts, system))
        if (list.size > 500) {
            list.removeRange(0, max(0, list.size - 500))
        }
        val existing = contacts[peer]
        contacts[peer] = (existing ?: Contact(peer)).copy(
            lastText = if (mine) "You: $text" else text,
            lastTs = ts,
            online = if (mine) existing?.online ?: false else true,
        )
        scheduleHistorySave()
        if (!system) requestSyncSoon()
    }

    fun notify(message: String) {
        notice = message
        scope.launch {
            delay(4500)
            if (notice == message) notice = null
        }
    }

    private fun friendly(raw: String?): String {
        val error = raw?.trim().orEmpty()
        if (error.isEmpty()) return "Something went wrong."
        return when {
            error.contains("no_such_user", true) ->
                "No account with that name yet."

            error.contains("InvalidTag", true) ||
                error.contains("CryptoError", true) ||
                error.contains("wrong passphrase", true) ||
                error.contains("VaultError", true) ||
                error.contains("decrypt", true) ->
                "Wrong password. Tap \"Use a recovery key\" to reset it."

            error.contains("Connection", true) ||
                error.contains("timed out", true) ||
                error.contains("TimeoutError", true) ||
                error.contains("refused", true) ||
                error.contains("getaddrinfo", true) ||
                error.contains("handshake", true) ||
                error.contains("Network", true) ||
                error.contains("EOF", true) ->
                "Can't reach the relay right now. Check your connection."

            error.contains("no saved account", true) ||
                error.contains("no longer valid", true) ->
                "Sign in again to unlock your vault."



            error.contains("avatar_too_large", true) ->
                "That picture is too big."

            error.contains("bad_avatar", true) ->
                "That picture couldn't be read."

            else -> error
        }
    }
}
