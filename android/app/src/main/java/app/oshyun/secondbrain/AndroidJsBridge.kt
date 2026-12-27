package app.oshyun.secondbrain

import android.content.Context
import android.content.Intent
import android.os.Build
import android.provider.Settings
import android.webkit.JavascriptInterface
import com.google.firebase.FirebaseApp
import org.json.JSONArray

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
    private val onSetPullToRefreshEnabled: (enabled: Boolean) -> Unit,
    private val onUpdatePullToRefresh: (direction: String, progress: Float, ready: Boolean, bottomOffsetDp: Float) -> Unit,
    private val onFinishPullToRefresh: (direction: String, shouldTrigger: Boolean, bottomOffsetDp: Float) -> Unit,
    private val onCancelPullToRefresh: () -> Unit,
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
        onShareText(title.orEmpty().ifBlank { "Second Bot 답변" }, body)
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
    fun setPullToRefreshEnabled(enabled: Boolean) {
        onSetPullToRefreshEnabled(enabled)
    }

    @JavascriptInterface
    fun updatePullToRefresh(direction: String?, progress: Float, ready: Boolean, bottomOffsetDp: Float) {
        val dir = if (direction == NativePullRefreshView.DIRECTION_BOTTOM) {
            NativePullRefreshView.DIRECTION_BOTTOM
        } else {
            NativePullRefreshView.DIRECTION_TOP
        }
        onUpdatePullToRefresh(dir, progress, ready, bottomOffsetDp)
    }

    @JavascriptInterface
    fun finishPullToRefresh(direction: String?, shouldTrigger: Boolean, bottomOffsetDp: Float) {
        val dir = if (direction == NativePullRefreshView.DIRECTION_BOTTOM) {
            NativePullRefreshView.DIRECTION_BOTTOM
        } else {
            NativePullRefreshView.DIRECTION_TOP
        }
        onFinishPullToRefresh(dir, shouldTrigger, bottomOffsetDp)
    }

    @JavascriptInterface
    fun cancelPullToRefresh() {
        onCancelPullToRefresh()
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
        onGenerationStateChanged(roomId, title, statusText, isRunning, null, 0L)
    }

    @JavascriptInterface
    fun onGenerationStateChanged(
        roomId: String?,
        title: String?,
        statusText: String?,
        isRunning: Boolean,
        turnId: String?,
    ) {
        onGenerationStateChanged(roomId, title, statusText, isRunning, turnId, 0L)
    }

    @JavascriptInterface
    fun onGenerationStateChanged(
        roomId: String?,
        title: String?,
        statusText: String?,
        isRunning: Boolean,
        turnId: String?,
        startedAtMs: Long,
    ) {
        val cleanRoom = roomId?.trim().orEmpty()
        val roomKey = AppState.keyForRoom(cleanRoom)
        val cleanTurnId = turnId?.trim().orEmpty()
        val now = System.currentTimeMillis()

        if (!isRunning) {
            val cleared = synchronized(AppState.progressLock) {
                val prev = AppState.runningRooms[roomKey]
                if (prev != null &&
                    cleanTurnId.isNotEmpty() &&
                    prev.turnId.isNotEmpty() &&
                    prev.turnId != cleanTurnId
                ) {
                    return@synchronized false
                }
                AppState.runningRooms.remove(roomKey)
                NotificationHelper.cancelProgressNotification(context, roomKey)
                true
            }
            if (cleared && roomKey == WidgetIntents.MASTER_ROOM_ID) {
                MasterResponseWidgetProvider.refreshAllAsync(context)
            }
            return
        }

        synchronized(AppState.progressLock) {
            val prev = AppState.runningRooms[roomKey]
            val isSameTurn = prev != null && (
                (cleanTurnId.isNotEmpty() && prev.turnId == cleanTurnId) ||
                    (cleanTurnId.isEmpty() && prev.turnId.isEmpty())
                )
            val resolvedTitle = title?.trim().orEmpty().ifEmpty { if (isSameTurn) prev?.title ?: "Second Bot" else "Second Bot" }
            val resolvedStatus = statusText?.trim().orEmpty().ifEmpty { "응답 생성 중…" }
            val fallbackStart = if (isSameTurn) prev!!.startedAtMs else now
            val resolvedStartedAtMs = AppState.normalizeStartedAtMs(
                startedAtMs = if (startedAtMs > 0L) startedAtMs else null,
                fallbackMs = fallbackStart,
            )
            val resolvedTurnId = cleanTurnId.ifEmpty { if (isSameTurn) prev?.turnId.orEmpty() else "" }

            AppState.runningRooms[roomKey] = RunningRoomInfo(
                roomId = roomKey,
                title = resolvedTitle,
                statusText = resolvedStatus,
                startedAtMs = resolvedStartedAtMs,
                turnId = resolvedTurnId,
                seq = AppState.nextProgressSeq(),
                updatedAtMs = now,
            )

            val mode = AppPrefs.getNotificationMode(context)
            if (mode == "off") return
            val viewingSameRoom = AppState.isForeground &&
                AppState.activeRoomId.isNotEmpty() &&
                AppState.keyForRoom(AppState.activeRoomId) == roomKey
            if (mode == "background" && viewingSameRoom) return
            NotificationHelper.showProgressNotification(
                context = context,
                roomId = roomKey,
                title = resolvedTitle,
                statusText = resolvedStatus,
                startedAtMs = resolvedStartedAtMs,
            )
        }
    }

    @JavascriptInterface
    fun syncRunningRooms(activeRoomIdsJson: String?) {
        val activeKeys = mutableSetOf<String>()
        if (!activeRoomIdsJson.isNullOrBlank()) {
            runCatching {
                val arr = JSONArray(activeRoomIdsJson)
                for (i in 0 until arr.length()) {
                    val id = arr.optString(i, "").trim()
                    if (id.isNotEmpty()) {
                        activeKeys.add(AppState.keyForRoom(id))
                    }
                }
            }
        }
        synchronized(AppState.progressLock) {
            val staleKeys = AppState.runningRooms.keys.filter { it !in activeKeys }
            for (key in staleKeys) {
                AppState.runningRooms.remove(key)
                NotificationHelper.cancelProgressNotification(context, key)
            }
        }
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
            title = title?.ifBlank { "Second Bot 테스트 알림" } ?: "Second Bot 테스트 알림",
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
            title = title?.trim().orEmpty().ifEmpty { "Second Bot" },
            statusText = "응답 생성 중… (테스트 알림)",
            startedAtMs = System.currentTimeMillis(),
        )
    }

    @JavascriptInterface
    fun syncFcmToken() {
        onSyncFcmToken()
    }
}
