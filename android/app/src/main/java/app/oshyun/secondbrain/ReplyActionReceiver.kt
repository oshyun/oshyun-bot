package app.oshyun.secondbrain

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.RemoteInput
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

class ReplyActionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val remoteInput = RemoteInput.getResultsFromIntent(intent) ?: return
        val replyText = remoteInput.getCharSequence(NotificationHelper.KEY_TEXT_REPLY)
            ?.toString()
            ?.trim()
            .orEmpty()
        if (replyText.isEmpty()) return

        val roomId = intent.getStringExtra(NotificationHelper.EXTRA_ROOM_ID).orEmpty()
        val roomKey = AppState.keyForRoom(roomId)
        val notifId = intent.getIntExtra(
            NotificationHelper.EXTRA_NOTIFICATION_ID,
            NotificationHelper.notificationIdForRoom(roomKey)
        )
        val channelId = intent.getStringExtra(NotificationHelper.EXTRA_CHANNEL_ID)
            ?: NotificationChannels.CHANNEL_CHAT
        val originalTitle = intent.getStringExtra(NotificationHelper.EXTRA_ORIGINAL_TITLE)
            ?: "second-bot"

        val replyGen = AppState.bumpRoomNotificationGen(roomKey)

        NotificationHelper.updateNotificationStatus(
            context = context,
            notifId = notifId,
            channelId = channelId,
            title = originalTitle,
            statusText = "답장 전송 중…",
            autoCancel = false,
        )

        val pendingResult = goAsync()
        val appContext = context.applicationContext
        val serverUrl = AppPrefs.getServerUrl(appContext)

        CoroutineScope(Dispatchers.IO).launch {
            try {
                val ok = ServerApiClient.sendQuickReply(serverUrl, roomId, replyText)
                if (AppState.getRoomNotificationGen(roomKey) != replyGen) {
                    return@launch
                }
                if (ok) {
                    NotificationHelper.updateNotificationStatus(
                        context = appContext,
                        notifId = notifId,
                        channelId = channelId,
                        title = originalTitle,
                        statusText = "답장 전송됨: $replyText",
                        autoCancel = true,
                    )
                    delay(2000)
                    if (AppState.getRoomNotificationGen(roomKey) == replyGen) {
                        NotificationManagerCompat.from(appContext).cancel(notifId)
                    }
                } else {
                    NotificationHelper.updateNotificationStatus(
                        context = appContext,
                        notifId = notifId,
                        channelId = channelId,
                        title = originalTitle,
                        statusText = "답장 전송 실패 — 앱에서 다시 시도해 주세요.",
                        autoCancel = true,
                    )
                }
            } finally {
                pendingResult.finish()
            }
        }
    }
}
