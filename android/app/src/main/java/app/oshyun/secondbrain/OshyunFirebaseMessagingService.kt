package app.oshyun.secondbrain

import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

class OshyunFirebaseMessagingService : FirebaseMessagingService() {
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onNewToken(token: String) {
        super.onNewToken(token)
        AppPrefs.setFcmToken(applicationContext, token)
        val serverUrl = AppPrefs.getServerUrl(applicationContext)
        serviceScope.launch {
            ServerApiClient.registerFcmToken(serverUrl, token)
        }
    }

    override fun onMessageReceived(message: RemoteMessage) {
        super.onMessageReceived(message)
        val mode = AppPrefs.getNotificationMode(applicationContext)
        if (mode == "off") return

        val data = message.data
        val roomId = data["roomId"].orEmpty().trim()
        val isError = data["isError"] == "true"

        // 'background' 모드일 때 현재 포그라운드에서 같은 대화방을 보고 있으면 알림 생략
        if (mode == "background" && AppState.isForeground && roomId.isNotEmpty() && AppState.activeRoomId == roomId) {
            return
        }

        val title = data["title"] ?: message.notification?.title ?: "second-bot"
        val body = data["body"] ?: message.notification?.body ?: "답변이 도착했습니다."
        val channel = data["channel"] ?: NotificationChannels.CHANNEL_CHAT

        NotificationHelper.showMessageNotification(
            context = applicationContext,
            title = title,
            body = body,
            roomId = roomId,
            channelId = channel,
            isError = isError,
        )
    }
}
