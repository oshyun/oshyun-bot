package app.oshyun.secondbrain

import android.content.Context
import android.content.Intent
import android.os.Build
import android.provider.Settings
import android.webkit.JavascriptInterface
import com.google.firebase.FirebaseApp

class AndroidJsBridge(
    private val context: Context,
    private val onRequestNotificationPermission: () -> Unit,
    private val onSyncFcmToken: () -> Unit,
    private val onCheckForAppUpdate: () -> Unit,
    private val onPerformHaptic: (style: String) -> Unit,
    private val onShareText: (title: String, text: String) -> Unit,
    private val onStartNativeSpeechInput: () -> Unit,
    private val onSetKeepScreenOn: (enabled: Boolean) -> Unit,
    private val onPasteClipboardImage: () -> Unit,
) {
    @JavascriptInterface
    fun isNativeApp(): Boolean = true

    @JavascriptInterface
    fun isFcmConfigured(): Boolean = runCatching {
        FirebaseApp.getApps(context).isNotEmpty()
    }.getOrDefault(false)

    @JavascriptInterface
    fun getFcmToken(): String = AppPrefs.getFcmToken(context)

    @JavascriptInterface
    fun getAppVersionName(): String = BuildConfig.VERSION_NAME

    @JavascriptInterface
    fun getAppVersionCode(): Int = BuildConfig.VERSION_CODE

    @JavascriptInterface
    fun checkForAppUpdate() {
        onCheckForAppUpdate()
    }

    @JavascriptInterface
    fun performHaptic(style: String?) {
        onPerformHaptic(style?.trim().orEmpty().ifEmpty { "light" })
    }

    @JavascriptInterface
    fun shareText(title: String?, text: String?) {
        val body = text.orEmpty()
        if (body.isBlank()) return
        onShareText(title.orEmpty().ifBlank { "second-bot 답변" }, body)
    }

    @JavascriptInterface
    fun startNativeSpeechInput() {
        onStartNativeSpeechInput()
    }

    @JavascriptInterface
    fun setKeepScreenOn(enabled: Boolean) {
        onSetKeepScreenOn(enabled)
    }

    @JavascriptInterface
    fun hasClipboardImage(): Boolean = runCatching {
        SharePayloadHandler.hasClipboardImage(context)
    }.getOrDefault(false)

    @JavascriptInterface
    fun pasteClipboardImage(): Boolean {
        if (!hasClipboardImage()) return false
        onPasteClipboardImage()
        return true
    }

    @JavascriptInterface
    fun setActiveRoom(roomId: String?) {
        val clean = roomId?.trim().orEmpty()
        AppState.activeRoomId = clean
        if (clean.isNotEmpty()) {
            NotificationHelper.cancelRoomNotification(context, clean)
            if (AppPrefs.getNotificationMode(context) == "background") {
                NotificationHelper.cancelProgressNotification(context, clean)
            }
        }
    }

    @JavascriptInterface
    fun setNotificationMode(mode: String?) {
        AppPrefs.setNotificationMode(context, mode ?: "background")
    }

    @JavascriptInterface
    fun onGenerationStateChanged(
        roomId: String?,
        title: String?,
        statusText: String?,
        isRunning: Boolean,
    ) {
        val cleanRoom = roomId?.trim().orEmpty()
        val roomKey = AppState.keyForRoom(cleanRoom)
        if (!isRunning) {
            AppState.runningRooms.remove(roomKey)
            NotificationHelper.cancelProgressNotification(context, cleanRoom)
            if (cleanRoom.isEmpty() || cleanRoom == WidgetIntents.MASTER_ROOM_ID) {
                MasterResponseWidgetProvider.refreshAllAsync(context)
            }
            return
        }
        val prev = AppState.runningRooms[roomKey]
        val resolvedTitle = title?.trim().orEmpty().ifEmpty { prev?.title ?: "second-bot" }
        val resolvedStatus = statusText?.trim().orEmpty().ifEmpty { "응답 생성 중…" }
        val startedAtMs = prev?.startedAtMs ?: System.currentTimeMillis()
        AppState.runningRooms[roomKey] = RunningRoomInfo(
            roomId = cleanRoom,
            title = resolvedTitle,
            statusText = resolvedStatus,
            startedAtMs = startedAtMs,
        )

        val mode = AppPrefs.getNotificationMode(context)
        if (mode == "off") return
        val viewingSameRoom = AppState.isForeground && cleanRoom.isNotEmpty() && AppState.activeRoomId == cleanRoom
        if (mode == "background" && viewingSameRoom) return
        NotificationHelper.showProgressNotification(
            context = context,
            roomId = cleanRoom,
            title = resolvedTitle,
            statusText = resolvedStatus,
            startedAtMs = startedAtMs,
        )
    }

    @JavascriptInterface
    fun openChannelSettings(channelId: String?) {
        NotificationChannels.ensureAll(context)
        val normalized = NotificationChannels.normalize(channelId)
        val intent = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Intent(Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS).apply {
                putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName)
                putExtra(Settings.EXTRA_CHANNEL_ID, normalized)
            }
        } else {
            Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).apply {
                putExtra("app_package", context.packageName)
                putExtra("app_uid", context.applicationInfo.uid)
            }
        }
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        runCatching { context.startActivity(intent) }
    }

    @JavascriptInterface
    fun requestNotificationPermission() {
        onRequestNotificationPermission()
    }

    @JavascriptInterface
    fun sendTestLocalNotification(title: String?, body: String?, roomId: String?, channelId: String?) {
        val resolvedChannel = NotificationChannels.normalize(channelId)
        if (resolvedChannel == NotificationChannels.CHANNEL_PROGRESS) {
            sendTestProgressNotification(roomId, title)
            return
        }
        NotificationHelper.showMessageNotification(
            context = context,
            title = title?.ifBlank { "second-bot 테스트 알림" } ?: "second-bot 테스트 알림",
            body = body?.ifBlank { "인라인 답장 및 채널 설정을 테스트할 수 있습니다." }
                ?: "인라인 답장 및 채널 설정을 테스트할 수 있습니다.",
            roomId = roomId?.trim().orEmpty(),
            channelId = resolvedChannel,
            isError = resolvedChannel == NotificationChannels.CHANNEL_ERROR,
        )
    }

    @JavascriptInterface
    fun sendTestProgressNotification(roomId: String?, title: String?) {
        NotificationHelper.showProgressNotification(
            context = context,
            roomId = roomId?.trim().orEmpty(),
            title = title?.trim().orEmpty().ifEmpty { "second-bot" },
            statusText = "응답 생성 중… (테스트 알림)",
            startedAtMs = System.currentTimeMillis(),
        )
    }

    @JavascriptInterface
    fun syncFcmToken() {
        onSyncFcmToken()
    }
}
