package app.oshyun.secondbrain

import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

class OshyunFirebaseMessagingService : FirebaseMessagingService() {
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onDestroy() {
        serviceScope.cancel()
        super.onDestroy()
    }

    override fun onNewToken(token: String) {
        super.onNewToken(token)
        AppPrefs.setFcmToken(applicationContext, token)
        AppPrefs.setFcmTokenSynced(applicationContext, false)
        val serverUrl = AppPrefs.getServerUrl(applicationContext)
        serviceScope.launch {
            val ok = ServerApiClient.registerFcmToken(serverUrl, token)
            AppPrefs.setFcmTokenSynced(applicationContext, ok)
        }
    }

    override fun onMessageReceived(message: RemoteMessage) {
        super.onMessageReceived(message)
        val data = message.data
        val eventType = data["eventType"]?.trim().orEmpty().ifEmpty { "message" }
        val roomId = data["roomId"].orEmpty().trim()
        val roomKey = AppState.keyForRoom(roomId)
        val turnId = (data["turnId"] ?: data["jobId"]).orEmpty().trim()
        val incomingSeq = data["seq"]?.toLongOrNull() ?: 0L
        val mode = AppPrefs.getNotificationMode(applicationContext)

        when (eventType) {
            "progress_start", "progress_update" -> {
                val title = data["title"].orEmpty().ifBlank { "Second Bot" }
                val body = data["body"].orEmpty().ifBlank { "응답 생성 중…" }
                val rawStartedAt = data["startedAt"]?.toLongOrNull()
                val elapsedMs = data["elapsedMs"]?.toLongOrNull()
                val now = System.currentTimeMillis()

                synchronized(AppState.progressLock) {
                    val existing = AppState.runningRooms[roomKey]
                    if (existing != null && incomingSeq > 0L && existing.seq > 0L && incomingSeq < existing.seq) {
                        return
                    }
                    if (eventType == "progress_update" &&
                        existing != null &&
                        turnId.isNotEmpty() &&
                        existing.turnId.isNotEmpty() &&
                        existing.turnId != turnId
                    ) {
                        return
                    }

                    val isSameTurn = existing != null &&
                        (
                            (turnId.isNotEmpty() && existing.turnId == turnId) ||
                                (eventType == "progress_update" && (turnId.isEmpty() || existing.turnId.isEmpty()))
                            )
                    val fallbackMs = if (isSameTurn) existing!!.startedAtMs else now
                    val startedAtMs = AppState.normalizeStartedAtMs(
                        startedAtMs = rawStartedAt,
                        elapsedMs = elapsedMs,
                        fallbackMs = fallbackMs,
                    )
                    val resolvedTurnId = turnId.ifEmpty { if (isSameTurn) existing?.turnId.orEmpty() else "" }
                    val resolvedSeq = if (incomingSeq > 0L) incomingSeq else AppState.nextProgressSeq()

                    AppState.runningRooms[roomKey] = RunningRoomInfo(
                        roomId = roomKey,
                        title = title,
                        statusText = body,
                        startedAtMs = startedAtMs,
                        turnId = resolvedTurnId,
                        seq = resolvedSeq,
                        updatedAtMs = now,
                    )
                    if (mode == "off") return
                    val viewingSameRoom = AppState.isForeground &&
                        AppState.activeRoomId.isNotEmpty() &&
                        AppState.keyForRoom(AppState.activeRoomId) == roomKey
                    if (mode == "background" && viewingSameRoom) return
                    NotificationHelper.showProgressNotification(
                        context = applicationContext,
                        roomId = roomKey,
                        title = title,
                        statusText = body,
                        startedAtMs = startedAtMs,
                    )
                }
            }

            "progress_cancel", "progress_done" -> {
                val cleared = synchronized(AppState.progressLock) {
                    val existing = AppState.runningRooms[roomKey]
                    if (existing != null &&
                        turnId.isNotEmpty() &&
                        existing.turnId.isNotEmpty() &&
                        existing.turnId != turnId
                    ) {
                        return@synchronized false
                    }
                    if (existing != null && incomingSeq > 0L && existing.seq > 0L && incomingSeq < existing.seq) {
                        return@synchronized false
                    }
                    AppState.runningRooms.remove(roomKey)
                    NotificationHelper.cancelProgressNotification(applicationContext, roomKey)
                    true
                }
                if (cleared && eventType == "progress_done" && roomKey == WidgetIntents.MASTER_ROOM_ID) {
                    MasterResponseWidgetProvider.refreshAllAsync(applicationContext)
                }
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
                val shouldClearProgress = synchronized(AppState.progressLock) {
                    val existing = AppState.runningRooms[roomKey]
                    val clear = existing == null ||
                        turnId.isEmpty() ||
                        existing.turnId.isEmpty() ||
                        existing.turnId == turnId
                    if (clear) {
                        AppState.runningRooms.remove(roomKey)
                        NotificationHelper.cancelProgressNotification(applicationContext, roomKey)
                    }
                    clear
                }
                if (roomKey == WidgetIntents.MASTER_ROOM_ID) {
                    MasterResponseWidgetProvider.refreshAllAsync(applicationContext)
                }
                if (mode == "off") return

                val isError = data["isError"] == "true"
                val viewingSameRoom = AppState.isForeground &&
                    AppState.activeRoomId.isNotEmpty() &&
                    AppState.keyForRoom(AppState.activeRoomId) == roomKey
                if (mode == "background" && viewingSameRoom) {
                    return
                }

                val title = data["title"] ?: message.notification?.title ?: "Second Bot"
                val body = data["body"] ?: message.notification?.body ?: "답변이 도착했습니다."
                val channel = data["channel"] ?: NotificationChannels.CHANNEL_CHAT

                NotificationHelper.showMessageNotification(
                    context = applicationContext,
                    title = title,
                    body = body,
                    roomId = roomKey,
                    channelId = channel,
                    isError = isError,
                    cancelProgress = shouldClearProgress,
                )
            }
        }
    }
}
