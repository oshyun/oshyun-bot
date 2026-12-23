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
        val data = message.data
        val eventType = data["eventType"]?.trim().orEmpty().ifEmpty { "message" }
        val roomId = data["roomId"].orEmpty().trim()
        val roomKey = AppState.keyForRoom(roomId)
        val mode = AppPrefs.getNotificationMode(applicationContext)

        when (eventType) {
            "progress_start", "progress_update" -> {
                val title = data["title"].orEmpty().ifBlank { "second-bot" }
                val body = data["body"].orEmpty().ifBlank { "응답 생성 중…" }
                val startedAtMs = data["startedAt"]?.toLongOrNull()
                    ?: AppState.runningRooms[roomKey]?.startedAtMs
                    ?: System.currentTimeMillis()
                AppState.runningRooms[roomKey] = RunningRoomInfo(
                    roomId = roomId,
                    title = title,
                    statusText = body,
                    startedAtMs = startedAtMs,
                )
                if (mode == "off") return
                val viewingSameRoom = AppState.isForeground && roomId.isNotEmpty() && AppState.activeRoomId == roomId
                if (mode == "background" && viewingSameRoom) return
                NotificationHelper.showProgressNotification(
                    context = applicationContext,
                    roomId = roomId,
                    title = title,
                    statusText = body,
                    startedAtMs = startedAtMs,
                )
            }

            "progress_cancel", "progress_done" -> {
                AppState.runningRooms.remove(roomKey)
                NotificationHelper.cancelProgressNotification(applicationContext, roomId)
            }

            "app_update" -> {
                val remoteCode = data["versionCode"]?.toIntOrNull() ?: 0
                if (remoteCode > BuildConfig.VERSION_CODE) {
                    val vName = data["versionName"].orEmpty().ifBlank { remoteCode.toString() }
                    val body = data["body"].orEmpty()
                    NotificationHelper.showUpdateAvailableNotification(
                        context = applicationContext,
                        versionName = vName,
                        body = body,
                    )
                }
            }

            else -> {
                AppState.runningRooms.remove(roomKey)
                NotificationHelper.cancelProgressNotification(applicationContext, roomId)
                if (mode == "off") return

                val isError = data["isError"] == "true"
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
    }
}
