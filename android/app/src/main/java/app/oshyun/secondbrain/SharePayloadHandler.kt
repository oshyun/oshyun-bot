package app.oshyun.secondbrain

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.OpenableColumns
import android.util.Base64
import android.widget.Toast
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream

data class SharedFile(
    val name: String,
    val mimeType: String,
    val base64: String,
)

data class SharedPayload(
    val text: String,
    val files: List<SharedFile>,
)

/** 다른 앱(갤러리, 브라우저, 문서 등)에서 공유한 텍스트·이미지·파일을 안전하게 추출한다. */
object SharePayloadHandler {
    private const val MAX_FILE_BYTES = 12 * 1024 * 1024L // 12MB

    fun extractFromIntent(context: Context, intent: Intent?): SharedPayload? {
        if (intent == null) return null
        val action = intent.action ?: return null
        if (action != Intent.ACTION_SEND && action != Intent.ACTION_SEND_MULTIPLE) {
            return null
        }

        val subject = intent.getStringExtra(Intent.EXTRA_SUBJECT).orEmpty().trim()
        val extraText = intent.getStringExtra(Intent.EXTRA_TEXT).orEmpty().trim()
        val combinedText = buildString {
            if (subject.isNotEmpty() && extraText.isNotEmpty() && !extraText.contains(subject)) {
                append(subject)
                append('\n')
                append(extraText)
            } else {
                append(extraText.ifEmpty { subject })
            }
        }

        val uris = mutableListOf<Uri>()
        when (action) {
            Intent.ACTION_SEND -> {
                getParcelableExtraUri(intent, Intent.EXTRA_STREAM)?.let { uris.add(it) }
            }
            Intent.ACTION_SEND_MULTIPLE -> {
                uris.addAll(getParcelableArrayListExtraUri(intent, Intent.EXTRA_STREAM))
            }
        }

        val files = mutableListOf<SharedFile>()
        var skippedLargeCount = 0
        for (uri in uris) {
            val info = readSharedUri(context, uri)
            if (info == null) {
                skippedLargeCount++
            } else {
                files.add(info)
            }
        }

        if (skippedLargeCount > 0) {
            Toast.makeText(
                context,
                "12MB 초과 파일 ${skippedLargeCount}건은 공유에서 제외되었습니다.",
                Toast.LENGTH_LONG
            ).show()
        }

        if (combinedText.isEmpty() && files.isEmpty()) return null
        return SharedPayload(text = combinedText, files = files)
    }

    fun toFilesJson(files: List<SharedFile>): String {
        val arr = JSONArray()
        for (f in files) {
            arr.put(
                JSONObject().apply {
                    put("name", f.name)
                    put("mimeType", f.mimeType)
                    put("base64", f.base64)
                }
            )
        }
        return arr.toString()
    }

    private fun readSharedUri(context: Context, uri: Uri): SharedFile? {
        val resolver = context.contentResolver
        var displayName = ""
        runCatching {
            resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use { c ->
                if (c.moveToFirst()) {
                    val nameIdx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    if (nameIdx >= 0) displayName = c.getString(nameIdx).orEmpty()
                    val sizeIdx = c.getColumnIndex(OpenableColumns.SIZE)
                    if (sizeIdx >= 0 && !c.isNull(sizeIdx) && c.getLong(sizeIdx) > MAX_FILE_BYTES) {
                        return null
                    }
                }
            }
        }
        val mimeType = resolver.getType(uri)?.ifBlank { null } ?: "application/octet-stream"
        if (displayName.isBlank()) {
            val ext = mimeType.substringAfter('/', "bin").substringBefore(';')
            displayName = "shared_${System.currentTimeMillis()}.$ext"
        }

        return try {
            val bytes = resolver.openInputStream(uri)?.use { input ->
                val out = ByteArrayOutputStream()
                val buf = ByteArray(16 * 1024)
                var total = 0L
                while (true) {
                    val n = input.read(buf)
                    if (n <= 0) break
                    total += n
                    if (total > MAX_FILE_BYTES) return null
                    out.write(buf, 0, n)
                }
                out.toByteArray()
            } ?: return null
            SharedFile(
                name = displayName,
                mimeType = mimeType,
                base64 = Base64.encodeToString(bytes, Base64.NO_WRAP),
            )
        } catch (_: Exception) {
            null
        }
    }

    @Suppress("DEPRECATION")
    private fun getParcelableExtraUri(intent: Intent, name: String): Uri? =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            intent.getParcelableExtra(name, Uri::class.java)
        } else {
            intent.getParcelableExtra(name)
        }

    @Suppress("DEPRECATION")
    private fun getParcelableArrayListExtraUri(intent: Intent, name: String): List<Uri> =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            intent.getParcelableArrayListExtra(name, Uri::class.java).orEmpty()
        } else {
            intent.getParcelableArrayListExtra<Uri>(name).orEmpty()
        }
}
