package app.oshyun.secondbrain

import android.content.Context
import android.net.Uri
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputConnection
import android.webkit.WebView
import androidx.core.view.ContentInfoCompat
import androidx.core.view.ViewCompat
import androidx.core.view.inputmethod.EditorInfoCompat
import androidx.core.view.inputmethod.InputConnectionCompat

/**
 * 삼성 키보드·Gboard의 [썸네일 + 붙여넣기] IME 리치 콘텐츠(commitContent)를
 * 직접 수신하기 위한 커스텀 WebView.
 */
class RichContentWebView(context: Context) : WebView(context) {

    var onImageStreamsReceived: ((List<OpenedSharedStream>) -> Unit)? = null

    init {
        ViewCompat.setOnReceiveContentListener(this, SUPPORTED_IMAGE_MIME_TYPES) { _, payload ->
            handleReceivedContent(payload)
        }
    }

    override fun onCreateInputConnection(outAttrs: EditorInfo): InputConnection? {
        val base = super.onCreateInputConnection(outAttrs) ?: return null
        EditorInfoCompat.setContentMimeTypes(outAttrs, SUPPORTED_IMAGE_MIME_TYPES)
        return InputConnectionCompat.createWrapper(this, base, outAttrs)
    }

    private fun handleReceivedContent(payload: ContentInfoCompat): ContentInfoCompat? {
        val split = payload.partition { item -> item.uri != null }
        val uriContent = split.first
        val remaining = split.second

        if (uriContent != null) {
            val clip = uriContent.clip
            val openedStreams = mutableListOf<OpenedSharedStream>()
            val seenUris = mutableSetOf<Uri>()
            for (i in 0 until clip.itemCount) {
                val uri = clip.getItemAt(i).uri ?: continue
                if (!seenUris.add(uri)) continue
                // IME 임시 URI 읽기 권한 만료 전에 동기적으로 InputStream 확보
                SharePayloadHandler.openUriStream(context, uri, fallbackMime = "image/png")
                    ?.let { openedStreams.add(it) }
            }
            if (openedStreams.isNotEmpty()) {
                onImageStreamsReceived?.invoke(openedStreams)
            }
        }
        return remaining
    }

    companion object {
        val SUPPORTED_IMAGE_MIME_TYPES = arrayOf(
            "image/png",
            "image/jpeg",
            "image/webp",
            "image/gif",
            "image/*",
        )
    }
}
