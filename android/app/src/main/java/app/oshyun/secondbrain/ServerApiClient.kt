package app.oshyun.secondbrain

import android.os.Build
import android.webkit.CookieManager
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL

object ServerApiClient {
    private fun applyCommonHeaders(conn: HttpURLConnection, cleanBase: String) {
        conn.connectTimeout = 8000
        conn.readTimeout = 15000
        conn.setRequestProperty("User-Agent", "OshyunAndroidApp/1.0")
        val cookie = runCatching { CookieManager.getInstance().getCookie(cleanBase) }.getOrNull()
        if (!cookie.isNullOrBlank()) {
            conn.setRequestProperty("Cookie", cookie)
        }
    }

    private fun postJson(serverUrl: String, path: String, body: JSONObject): Boolean {
        val cleanBase = serverUrl.trimEnd('/')
        var conn: HttpURLConnection? = null
        return try {
            conn = (URL("$cleanBase$path").openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                doOutput = true
                instanceFollowRedirects = false
                applyCommonHeaders(this, cleanBase)
                setRequestProperty("Content-Type", "application/json; charset=UTF-8")
            }
            OutputStreamWriter(conn.outputStream, Charsets.UTF_8).use { writer ->
                writer.write(body.toString())
                writer.flush()
            }
            if (conn.responseCode !in 200..299) return false
            val contentType = conn.contentType.orEmpty().lowercase()
            if (!contentType.contains("application/json")) return false
            val raw = conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }.trim()
            if (raw.isEmpty()) return false
            val json = JSONObject(raw)
            if (json.has("ok") && !json.optBoolean("ok", false)) return false
            true
        } catch (_: Exception) {
            false
        } finally {
            conn?.disconnect()
        }
    }

    suspend fun registerFcmToken(serverUrl: String, token: String): Boolean =
        withContext(Dispatchers.IO) {
            if (token.isBlank()) return@withContext false
            val payload = JSONObject().apply {
                put("token", token)
                put("deviceName", "${Build.MANUFACTURER} ${Build.MODEL}".trim())
                put("platform", "android")
            }
            postJson(serverUrl, "/api/fcm/register", payload)
        }

    suspend fun sendQuickReply(serverUrl: String, roomId: String, text: String): Boolean =
        withContext(Dispatchers.IO) {
            if (text.isBlank()) return@withContext false
            val payload = JSONObject().apply {
                put("roomId", roomId)
                put("text", text)
            }
            postJson(serverUrl, "/api/chat/quick-reply", payload)
        }

    suspend fun cancelRoom(serverUrl: String, roomId: String): Boolean =
        withContext(Dispatchers.IO) {
            val payload = JSONObject().apply {
                if (roomId.isNotBlank()) put("roomId", roomId)
            }
            postJson(serverUrl, "/api/chat/room/cancel", payload)
        }

    suspend fun fetchMasterLatest(serverUrl: String, limit: Int = 5): JSONObject? =
        withContext(Dispatchers.IO) {
            val cleanBase = serverUrl.trimEnd('/')
            val safeLimit = limit.coerceIn(1, 10)
            var conn: HttpURLConnection? = null
            try {
                conn = (URL("$cleanBase/api/widget/master-latest?limit=$safeLimit").openConnection() as HttpURLConnection).apply {
                    requestMethod = "GET"
                    instanceFollowRedirects = false
                    applyCommonHeaders(this, cleanBase)
                }
                if (conn.responseCode !in 200..299) return@withContext null
                val raw = conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
                JSONObject(raw)
            } catch (_: Exception) {
                null
            } finally {
                conn?.disconnect()
            }
        }

    suspend fun fetchLatestVersion(serverUrl: String): JSONObject? =
        withContext(Dispatchers.IO) {
            val cleanBase = serverUrl.trimEnd('/')
            var conn: HttpURLConnection? = null
            try {
                conn = (URL("$cleanBase/api/app/version").openConnection() as HttpURLConnection).apply {
                    requestMethod = "GET"
                    instanceFollowRedirects = false
                    applyCommonHeaders(this, cleanBase)
                }
                if (conn.responseCode !in 200..299) return@withContext null
                val raw = conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
                JSONObject(raw)
            } catch (_: Exception) {
                null
            } finally {
                conn?.disconnect()
            }
        }

    suspend fun downloadFile(
        serverUrl: String,
        path: String,
        destFile: File,
        onProgress: (downloadedBytes: Long, totalBytes: Long) -> Unit,
    ): Boolean = withContext(Dispatchers.IO) {
        val cleanBase = serverUrl.trimEnd('/')
        val fullUrl = if (path.startsWith("http://") || path.startsWith("https://")) {
            path
        } else {
            "$cleanBase/${path.trimStart('/')}"
        }
        var conn: HttpURLConnection? = null
        try {
            val targetUrl = URL(fullUrl)
            val baseUrl = URL(cleanBase)
            val isSameOrigin = targetUrl.host.equals(baseUrl.host, ignoreCase = true) &&
                targetUrl.protocol.equals(baseUrl.protocol, ignoreCase = true) &&
                (targetUrl.port == baseUrl.port)
            destFile.parentFile?.mkdirs()
            conn = (targetUrl.openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                if (isSameOrigin) {
                    applyCommonHeaders(this, cleanBase)
                    instanceFollowRedirects = false
                } else {
                    connectTimeout = 10000
                    setRequestProperty("User-Agent", "OshyunBotAndroid/1.0")
                }
                readTimeout = 60000
            }
            if (conn.responseCode !in 200..299) return@withContext false
            val total = conn.contentLengthLong
            var downloaded = 0L
            conn.inputStream.use { input ->
                FileOutputStream(destFile).use { output ->
                    val buffer = ByteArray(16 * 1024)
                    while (true) {
                        val read = input.read(buffer)
                        if (read <= 0) break
                        output.write(buffer, 0, read)
                        downloaded += read
                        onProgress(downloaded, total)
                    }
                    output.flush()
                }
            }
            true
        } catch (_: Exception) {
            runCatching { destFile.delete() }
            false
        } finally {
            conn?.disconnect()
        }
    }
}
