package app.oshyun.secondbrain

import android.os.Build
import android.webkit.CookieManager
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL

object ServerApiClient {
    private fun postJson(serverUrl: String, path: String, body: JSONObject): Boolean {
        val cleanBase = serverUrl.trimEnd('/')
        val url = URL("$cleanBase$path")
        var conn: HttpURLConnection? = null
        return try {
            conn = (url.openConnection() as HttpURLConnection).apply {
                requestMethod = "POST"
                connectTimeout = 8000
                readTimeout = 10000
                doOutput = true
                setRequestProperty("Content-Type", "application/json; charset=UTF-8")
                setRequestProperty("User-Agent", "OshyunAndroidApp/1.0")
                val cookie = runCatching { CookieManager.getInstance().getCookie(cleanBase) }.getOrNull()
                if (!cookie.isNullOrBlank()) {
                    setRequestProperty("Cookie", cookie)
                }
            }
            OutputStreamWriter(conn.outputStream, Charsets.UTF_8).use { writer ->
                writer.write(body.toString())
                writer.flush()
            }
            val code = conn.responseCode
            code in 200..299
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
}
