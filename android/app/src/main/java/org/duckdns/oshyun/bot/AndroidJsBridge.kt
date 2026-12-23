package org.duckdns.oshyun.bot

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
    fun setActiveRoom(roomId: String?) {
        val clean = roomId?.trim().orEmpty()
        AppState.activeRoomId = clean
        if (clean.isNotEmpty()) {
            NotificationHelper.cancelRoomNotification(context, clean)
        }
    }

    @JavascriptInterface
    fun setNotificationMode(mode: String?) {
        AppPrefs.setNotificationMode(context, mode ?: "background")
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
        NotificationHelper.showMessageNotification(
            context = context,
            title = title?.ifBlank { "oshyun-bot 테스트 알림" } ?: "oshyun-bot 테스트 알림",
            body = body?.ifBlank { "인라인 답장 및 채널 설정을 테스트할 수 있습니다." }
                ?: "인라인 답장 및 채널 설정을 테스트할 수 있습니다.",
            roomId = roomId?.trim().orEmpty(),
            channelId = resolvedChannel,
            isError = resolvedChannel == NotificationChannels.CHANNEL_ERROR,
        )
    }

    @JavascriptInterface
    fun syncFcmToken() {
        onSyncFcmToken()
    }
}
