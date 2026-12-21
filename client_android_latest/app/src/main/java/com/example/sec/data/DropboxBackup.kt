package com.example.sec.data

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.util.Base64
import com.example.sec.bg.AppVisibility
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.SocketTimeoutException
import java.net.URL
import java.net.URLEncoder
import java.nio.charset.StandardCharsets
import java.security.MessageDigest
import java.security.SecureRandom

/**
 * Dropbox App Folder backup transport.
 *
 * OAuth 2.0 authorization code + PKCE as a public client (no app secret).
 * The token only allows reading and writing the app's own folder
 * (Apps/SEC Secure Chat); everything uploaded is already encrypted.
 */
object DropboxBackup {
    private const val APP_KEY = "0kayd3bu803jp13"
    private const val REDIRECT_PORT = 53682
    private const val REDIRECT_PATH = "/dbx"
    private const val REDIRECT_URI = "http://localhost:$REDIRECT_PORT$REDIRECT_PATH"
    private const val AUTH_URL = "https://www.dropbox.com/oauth2/authorize"
    private const val TOKEN_URL = "https://api.dropboxapi.com/oauth2/token"
    private const val API = "https://api.dropboxapi.com/2"
    private const val CONTENT = "https://content.dropboxapi.com/2"
    private const val RETURN_URL = "sec://oauth/done"

    private fun prefs(context: Context) =
        context.getSharedPreferences("sec_dropbox", Context.MODE_PRIVATE)

    fun isLinked(context: Context): Boolean =
        !prefs(context).getString("refresh", "").isNullOrBlank()

    fun email(context: Context): String =
        prefs(context).getString("email", "") ?: ""

    fun disconnect(context: Context) {
        prefs(context).edit().clear().apply()
    }

    private fun b64url(data: ByteArray): String =
        Base64.encodeToString(data, Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING)

    private fun randomUrlSafe(bytes: Int): String {
        val b = ByteArray(bytes)
        SecureRandom().nextBytes(b)
        return b64url(b)
    }

    private fun enc(value: String): String = URLEncoder.encode(value, "UTF-8")

    private fun https(
        method: String,
        urlStr: String,
        bearer: String?,
        contentType: String?,
        body: ByteArray?,
        headers: Map<String, String> = emptyMap(),
    ): Pair<Int, String> {
        val conn = URL(urlStr).openConnection() as HttpURLConnection
        conn.requestMethod = method
        conn.connectTimeout = 20000
        conn.readTimeout = 60000
        if (bearer != null) conn.setRequestProperty("Authorization", "Bearer $bearer")
        if (contentType != null) conn.setRequestProperty("Content-Type", contentType)
        for ((k, v) in headers) conn.setRequestProperty(k, v)
        if (body != null) {
            conn.doOutput = true
            conn.setFixedLengthStreamingMode(body.size)
            conn.outputStream.use { it.write(body) }
        }
        val code = conn.responseCode
        val stream = if (code >= 400) conn.errorStream else conn.inputStream
        val text = stream?.bufferedReader(StandardCharsets.UTF_8)?.use { it.readText() } ?: ""
        conn.disconnect()
        return code to text
    }

    private fun tokenPost(context: Context, pairs: List<Pair<String, String>>): JSONObject {
        val form = pairs.joinToString("&") { enc(it.first) + "=" + enc(it.second) }
        val (code, text) = https(
            "POST", TOKEN_URL, null, "application/x-www-form-urlencoded",
            form.toByteArray(StandardCharsets.UTF_8),
        )
        if (code != 200) {
            throw RuntimeException("Dropbox sign-in failed (${code}): ${text.take(180)}")
        }
        return JSONObject(text)
    }

    private fun ensureAccess(context: Context): String {
        val p = prefs(context)
        val access = p.getString("access", "").orEmpty()
        val expiresAt = p.getLong("expires_at", 0L)
        if (access.isNotEmpty() && System.currentTimeMillis() < expiresAt - 120000L) {
            return access
        }
        val refresh = p.getString("refresh", "").orEmpty()
        if (refresh.isBlank()) throw RuntimeException("Connect Dropbox first")
        val data = tokenPost(
            context,
            listOf(
                "grant_type" to "refresh_token",
                "refresh_token" to refresh,
                "client_id" to APP_KEY,
            ),
        )
        val fresh = data.getString("access_token")
        val expires = System.currentTimeMillis() + data.optLong("expires_in", 14400) * 1000L
        val edit = p.edit().putString("access", fresh).putLong("expires_at", expires)
        if (data.has("refresh_token")) edit.putString("refresh", data.getString("refresh_token"))
        edit.apply()
        return fresh
    }

    private fun rpc(context: Context, endpoint: String, jsonBody: String): JSONObject {
        val token = ensureAccess(context)
        val (code, text) = https(
            "POST", "$API/$endpoint", token, "application/json",
            jsonBody.toByteArray(StandardCharsets.UTF_8),
        )
        if (code >= 400) throw RuntimeException("Dropbox error $code: ${text.take(180)}")
        return if (text.isBlank()) JSONObject() else JSONObject(text)
    }

    private fun content(
        context: Context, endpoint: String, arg: JSONObject, body: ByteArray?,
    ): Pair<Int, String> {
        val token = ensureAccess(context)
        val headers = mapOf("Dropbox-API-Arg" to arg.toString())
        val contentType = if (body != null) "application/octet-stream" else null
        return https("POST", "$CONTENT/$endpoint", token, contentType, body, headers)
    }

    /** Runs the browser sign-in and blocks (call from Dispatchers.IO). */
    fun connect(context: Context, reuseExisting: Boolean = false): String {
        if (reuseExisting && isLinked(context)) return email(context)
        val server = ServerSocket()
        server.reuseAddress = true
        server.bind(InetSocketAddress(InetAddress.getByName("127.0.0.1"), REDIRECT_PORT))
        server.soTimeout = 240000
        try {
            val verifier = randomUrlSafe(48)
            val challenge = b64url(
                MessageDigest.getInstance("SHA-256")
                    .digest(verifier.toByteArray(StandardCharsets.US_ASCII))
            )
            val state = randomUrlSafe(16)
            val query = listOf(
                "client_id" to APP_KEY,
                "response_type" to "code",
                "token_access_type" to "offline",
                "code_challenge" to challenge,
                "code_challenge_method" to "S256",
                "redirect_uri" to REDIRECT_URI,
                "state" to state,
            ).joinToString("&") { enc(it.first) + "=" + enc(it.second) }
            val url = "$AUTH_URL?$query"
            Handler(Looper.getMainLooper()).post {
                val intent = Intent(Intent.ACTION_VIEW, Uri.parse(url))
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                context.startActivity(intent)
            }

            var code: String? = null
            var error: String? = null
            while (code == null && error == null) {
                val socket = try {
                    server.accept()
                } catch (te: SocketTimeoutException) {
                    throw RuntimeException("timed out waiting for Dropbox sign-in")
                }
                var c: String? = null
                var e: String? = null
                var gotState: String? = null
                socket.use { s ->
                    val reader = BufferedReader(InputStreamReader(s.inputStream, StandardCharsets.UTF_8))
                    val first = reader.readLine() ?: ""
                    val path = if (first.startsWith("GET ")) first.split(" ").getOrNull(1) ?: "/" else "/"
                    val parsed = Uri.parse("http://localhost$path")
                    val isCallback = parsed.path == REDIRECT_PATH
                    if (isCallback) {
                        c = parsed.getQueryParameter("code")
                        e = parsed.getQueryParameter("error")
                        gotState = parsed.getQueryParameter("state")
                    }
                    val html = if (c != null) {
                        "<html><head><meta name='viewport' content='width=device-width'><title>SEC</title></head>" +
                            "<body style='font-family:sans-serif;background:#0f1723;color:#e6eefc;text-align:center;padding:48px 20px'>" +
                            "<h2>Dropbox connected</h2><p>Returning to SEC...</p>" +
                            "<p style='margin-top:28px'><a href='$RETURN_URL' style='display:inline-block;padding:14px 26px;border-radius:12px;background:#62b6ff;color:#06121f;text-decoration:none;font-weight:bold'>Return to SEC</a></p>" +
                            "<script>setTimeout(function(){location.href='$RETURN_URL'}, 700);</script></body></html>"
                    } else if (e != null) {
                        "<html><body style='font-family:sans-serif;padding:24px'><h2>Sign-in did not finish</h2><p>You can close this tab and return to SEC.</p></body></html>"
                    } else {
                        ""
                    }
                    val bytes = html.toByteArray(StandardCharsets.UTF_8)
                    val header = "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n" +
                        "Content-Length: ${bytes.size}\r\nConnection: close\r\n\r\n"
                    s.getOutputStream().write(header.toByteArray(StandardCharsets.US_ASCII))
                    s.getOutputStream().write(bytes)
                    s.getOutputStream().flush()
                }
                if (c == null && e == null) continue
                if (e != null) error = e
                else if (gotState != state) error = "state mismatch"
                else code = c
            }
            if (error != null) throw RuntimeException("Dropbox returned: $error")

            // The browser was in front; wait until SEC is really back so the
            // token exchange isn't blocked by background network rules.
            val until = System.currentTimeMillis() + 180000L
            while (!AppVisibility.resumed && System.currentTimeMillis() < until) {
                Thread.sleep(200)
            }
            Thread.sleep(500)

            val data = tokenPost(
                context,
                listOf(
                    "code" to code!!,
                    "grant_type" to "authorization_code",
                    "redirect_uri" to REDIRECT_URI,
                    "code_verifier" to verifier,
                    "client_id" to APP_KEY,
                ),
            )
            val refresh = data.optString("refresh_token")
            if (refresh.isBlank()) {
                throw RuntimeException("Dropbox did not return a refresh token")
            }
            val expires = System.currentTimeMillis() + data.optLong("expires_in", 14400) * 1000L
            prefs(context).edit()
                .putString("refresh", refresh)
                .putString("access", data.optString("access_token"))
                .putLong("expires_at", expires)
                .putString("scope", data.optString("scope"))
                .apply()
            val account = rpc(context, "users/get_current_account", "null")
            val mail = account.optString("email", "")
            prefs(context).edit().putString("email", mail).apply()
            return mail
        } finally {
            runCatching { server.close() }
        }
    }

    private fun listRoot(context: Context): List<JSONObject> {
        val out = ArrayList<JSONObject>()
        var result = rpc(context, "files/list_folder", "{\"path\":\"\"}")
        while (true) {
            val entries = result.optJSONArray("entries") ?: JSONArray()
            for (i in 0 until entries.length()) {
                entries.optJSONObject(i)?.let { out.add(it) }
            }
            if (!result.optBoolean("has_more", false)) break
            val cursor = result.optString("cursor")
            if (cursor.isBlank()) break
            result = rpc(
                context, "files/list_folder/continue",
                JSONObject().put("cursor", cursor).toString(),
            )
        }
        return out
    }

    fun savedCursor(context: Context): String? {
        val value = prefs(context).getString("cursor", "") ?: ""
        return value.ifBlank { null }
    }

    fun saveCursor(context: Context, cursor: String) {
        prefs(context).edit().putString("cursor", cursor).apply()
    }

    fun resetCursor(context: Context) {
        prefs(context).edit().remove("cursor").apply()
    }

    /** Incremental listing: one API call per poll once a cursor exists. */
    fun pollChanges(context: Context, cursor: String?): Pair<List<JSONObject>, String> {
        var result = if (cursor.isNullOrBlank()) {
            rpc(context, "files/list_folder", "{\"path\":\"\",\"recursive\":false}")
        } else {
            rpc(context, "files/list_folder/continue", JSONObject().put("cursor", cursor).toString())
        }
        val out = ArrayList<JSONObject>()
        var next = cursor ?: ""
        while (true) {
            val entries = result.optJSONArray("entries") ?: JSONArray()
            for (i in 0 until entries.length()) {
                entries.optJSONObject(i)?.let { out.add(it) }
            }
            next = result.optString("cursor", next)
            if (!result.optBoolean("has_more", false)) break
            if (next.isBlank()) break
            result = rpc(
                context, "files/list_folder/continue",
                JSONObject().put("cursor", next).toString(),
            )
        }
        return out to next
    }

    fun downloadOne(context: Context, name: String): String? {
        val (code, body) = content(
            context, "files/download",
            JSONObject().put("path", "/" + name.trimStart('/')), null,
        )
        if (code == 409) return null
        if (code >= 400) throw RuntimeException("Dropbox download failed ($code): ${body.take(160)}")
        return body
    }

    fun upload(context: Context, name: String, text: String) {
        val arg = JSONObject()
            .put("path", "/" + name.trimStart('/'))
            .put("mode", "overwrite")
            .put("autorename", false)
            .put("mute", true)
        val (code, body) = content(context, "files/upload", arg, text.toByteArray(StandardCharsets.UTF_8))
        if (code >= 400) throw RuntimeException("Dropbox upload failed ($code): ${body.take(160)}")
    }

    fun downloadNamed(context: Context, name: String): String? {
        val exists = listRoot(context).any {
            it.optString(".tag") == "file" && it.optString("name") == name
        }
        if (!exists) return null
        val (code, body) = content(
            context, "files/download",
            JSONObject().put("path", "/" + name.trimStart('/')), null,
        )
        if (code == 409) return null
        if (code >= 400) throw RuntimeException("Dropbox download failed ($code): ${body.take(160)}")
        return body
    }

    fun downloadAll(context: Context, prefix: String): List<Pair<String, String>> {
        val out = ArrayList<Pair<String, String>>()
        for (entry in listRoot(context)) {
            if (entry.optString(".tag") != "file") continue
            val name = entry.optString("name")
            if (!name.startsWith(prefix)) continue
            val (code, body) = content(
                context, "files/download", JSONObject().put("path", "/$name"), null,
            )
            if (code >= 400) continue
            out.add(name to body)
        }
        return out
    }

    fun deleteAll(context: Context, prefix: String): Int {
        var removed = 0
        for (entry in listRoot(context)) {
            if (entry.optString(".tag") != "file") continue
            val name = entry.optString("name")
            if (!name.startsWith(prefix)) continue
            val ok = runCatching {
                rpc(context, "files/delete_v2", JSONObject().put("path", "/$name").toString())
            }.isSuccess
            if (ok) removed++
        }
        return removed
    }
}
