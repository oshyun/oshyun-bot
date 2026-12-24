package app.oshyun.secondbrain

import android.content.ClipboardManager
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
import java.io.InputStream

data class SharedFile(
    val name: String,
    val mimeType: String,
    val base64: String,
)

data class OpenedSharedStream(
    val name: String,
    val mimeType: String,
    val inputStream: InputStream,
)

data class SharedPayload(
    val text: String,
    val files: List<SharedFile>,
)

/** 다른 앱에서 공유하거나 IME·클립보드로 붙여넣은 텍스트·이미지·파일을 안전하게 추출한다. */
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
            val info = readSharedUri(context, uri, fallbackMime = "application/octet-stream")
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

    /** Android 12+ 클립보드 접근 토스트를 유발하지 않고 MIME 설명만으로 이미지 존재 여부를 확인한다. */
    fun hasClipboardImage(context: Context): Boolean {
        val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager ?: return false
        val desc = cm.primaryClipDescription ?: return false
        for (i in 0 until desc.mimeTypeCount) {
            val mime = desc.getMimeType(i)
            if (mime.startsWith("image/", ignoreCase = true)) {
                return true
            }
        }
        return false
    }

    /** 클립보드 내 이미지 URI 아이템들을 읽어 SharedFile 목록으로 반환한다. */
    fun readClipboardImages(context: Context): List<SharedFile> {
        val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager ?: return emptyList()
        val clip = cm.primaryClip ?: return emptyList()
        val files = mutableListOf<SharedFile>()
        for (i in 0 until clip.itemCount) {
            val uri = clip.getItemAt(i).uri ?: continue
            val mime = context.contentResolver.getType(uri).orEmpty()
            if (mime.isNotEmpty() && !mime.startsWith("image/", ignoreCase = true)) {
                continue
            }
            readSharedUri(context, uri, fallbackMime = "image/png")?.let { files.add(it) }
        }
        return files
    }

    /** IME 임시 읽기 권한 만료 전에 동기적으로 InputStream과 메타데이터를 확보한다. */
    fun openUriStream(
        context: Context,
        uri: Uri,
        fallbackMime: String = "image/png",
    ): OpenedSharedStream? {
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
        val mimeType = resolver.getType(uri)?.ifBlank { null } ?: fallbackMime
        if (displayName.isBlank()) {
            val ext = mimeType.substringAfter('/', "png").substringBefore(';')
            val prefix = if (mimeType.startsWith("image/", ignoreCase = true)) "pasted" else "shared"
            displayName = "${prefix}_${System.currentTimeMillis()}.$ext"
        }
        val inputStream = try {
            resolver.openInputStream(uri)
        } catch (_: Exception) {
            null
        } ?: return null

        return OpenedSharedStream(
            name = displayName,
            mimeType = mimeType,
            inputStream = inputStream,
        )
    }

    /** 확보된 InputStream을 읽어 12MB 제한 내 Base64 SharedFile로 변환하고 스트림을 닫는다. */
    fun readOpenedStream(opened: OpenedSharedStream): SharedFile? {
        return try {
            val bytes = opened.inputStream.use { input ->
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
            }
            SharedFile(
                name = opened.name,
                mimeType = opened.mimeType,
                base64 = Base64.encodeToString(bytes, Base64.NO_WRAP),
            )
        } catch (_: Exception) {
            null
        }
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

    private fun readSharedUri(
        context: Context,
        uri: Uri,
        fallbackMime: String,
    ): SharedFile? {
        val opened = openUriStream(context, uri, fallbackMime = fallbackMime) ?: return null
        return readOpenedStream(opened)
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
