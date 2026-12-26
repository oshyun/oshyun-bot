package app.oshyun.secondbrain

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.RemoteInput
import androidx.core.content.ContextCompat

object NotificationHelper {
    const val EXTRA_ROOM_ID = "extra_room_id"
    const val EXTRA_NOTIFICATION_ID = "extra_notification_id"
    const val EXTRA_CHANNEL_ID = "extra_channel_id"
    const val EXTRA_ORIGINAL_TITLE = "extra_original_title"
    const val EXTRA_ACTION_UPDATE = "extra_action_update"
    const val KEY_TEXT_REPLY = "key_text_reply"

    private const val PROGRESS_ID_OFFSET = 500000
    private const val UPDATE_NOTIFICATION_ID = 999001

    fun notificationIdForRoom(roomId: String): Int {
        val key = AppState.keyForRoom(roomId)
        return (key.hashCode() and 0x3fffffff).coerceAtLeast(1)
    }

    fun progressNotificationIdForRoom(roomId: String): Int =
        notificationIdForRoom(roomId) + PROGRESS_ID_OFFSET

    fun showMessageNotification(
        context: Context,
        title: String,
        body: String,
        roomId: String,
        channelId: String,
        isError: Boolean = false,
        cancelProgress: Boolean = true,
    ) {
        // 완료/오류 알림 표시 시 기존 진행 중 알림을 먼저 제거해 잔존 방지
        if (cancelProgress) {
            cancelProgressNotification(context, roomId)
        }
        AppState.bumpRoomNotificationGen(roomId)

        NotificationChannels.ensureAll(context)
        val resolvedChannel = if (isError) {
            NotificationChannels.CHANNEL_ERROR
        } else {
            NotificationChannels.normalize(channelId)
        }
        val notifId = notificationIdForRoom(roomId)

        val openIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra(EXTRA_ROOM_ID, roomId)
        }
        val openPendingIntent = PendingIntent.getActivity(
            context,
            notifId,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val remoteInput = RemoteInput.Builder(KEY_TEXT_REPLY)
            .setLabel("빠른 답장 입력…")
            .build()

        val replyIntent = Intent(context, ReplyActionReceiver::class.java).apply {
            putExtra(EXTRA_ROOM_ID, roomId)
            putExtra(EXTRA_NOTIFICATION_ID, notifId)
            putExtra(EXTRA_CHANNEL_ID, resolvedChannel)
            putExtra(EXTRA_ORIGINAL_TITLE, title)
        }
        val replyFlags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE
        } else {
            PendingIntent.FLAG_UPDATE_CURRENT
        }
        val replyPendingIntent = PendingIntent.getBroadcast(
            context,
            notifId + 100000,
            replyIntent,
            replyFlags
        )

        val replyAction = NotificationCompat.Action.Builder(
            R.drawable.ic_notification,
            "답장",
            replyPendingIntent
        )
            .addRemoteInput(remoteInput)
            .setAllowGeneratedReplies(true)
            .build()

        val notification = NotificationCompat.Builder(context, resolvedChannel)
            .setSmallIcon(R.drawable.ic_notification)
            .setColor(ContextCompat.getColor(context, R.color.brand_accent))
            .setContentTitle(title.ifBlank { "second-bot" })
            .setContentText(body.ifBlank { "답변이 도착했습니다." })
            .setStyle(NotificationCompat.BigTextStyle().bigText(body.ifBlank { "답변이 도착했습니다." }))
            .setAutoCancel(true)
            .setContentIntent(openPendingIntent)
            .addAction(replyAction)
            .setCategory(if (isError) NotificationCompat.CATEGORY_ERROR else NotificationCompat.CATEGORY_MESSAGE)
            .setGroup("oshyun_room_${AppState.keyForRoom(roomId)}")
            .setPriority(
                if (resolvedChannel == NotificationChannels.CHANNEL_ERROR ||
                    resolvedChannel == NotificationChannels.CHANNEL_MASTER
                ) {
                    NotificationCompat.PRIORITY_HIGH
                } else {
                    NotificationCompat.PRIORITY_DEFAULT
                }
            )
            .build()

        try {
            NotificationManagerCompat.from(context).notify(notifId, notification)
        } catch (_: SecurityException) {
        }
    }

    fun showProgressNotification(
        context: Context,
        roomId: String,
        title: String,
        statusText: String,
        startedAtMs: Long,
    ) {
        NotificationChannels.ensureAll(context)
        val notifId = progressNotificationIdForRoom(roomId)

        val openIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra(EXTRA_ROOM_ID, roomId)
        }
        val openPendingIntent = PendingIntent.getActivity(
            context,
            notifId,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val cancelIntent = Intent(context, CancelActionReceiver::class.java).apply {
            putExtra(EXTRA_ROOM_ID, roomId)
        }
        val cancelPendingIntent = PendingIntent.getBroadcast(
            context,
            notifId + 200000,
            cancelIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val now = System.currentTimeMillis()
        val safeWhen = if (startedAtMs > 0L) minOf(startedAtMs, now) else now

        val notification = NotificationCompat.Builder(context, NotificationChannels.CHANNEL_PROGRESS)
            .setSmallIcon(R.drawable.ic_notification)
            .setColor(ContextCompat.getColor(context, R.color.brand_accent))
            .setContentTitle(title.ifBlank { "second-bot" })
            .setContentText(statusText.ifBlank { "응답 생성 중…" })
            .setProgress(0, 0, true)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setUsesChronometer(true)
            .setWhen(safeWhen)
            .setShowWhen(true)
            .setCategory(NotificationCompat.CATEGORY_PROGRESS)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setContentIntent(openPendingIntent)
            .addAction(R.drawable.ic_notification, "중단", cancelPendingIntent)
            .build()

        try {
            NotificationManagerCompat.from(context).notify(notifId, notification)
        } catch (_: SecurityException) {
        }
    }

    fun cancelProgressNotification(context: Context, roomId: String) {
        NotificationManagerCompat.from(context).cancel(progressNotificationIdForRoom(roomId))
    }

    fun showUpdateAvailableNotification(
        context: Context,
        versionName: String,
        body: String,
    ) {
        NotificationChannels.ensureAll(context)
        val openIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra(EXTRA_ACTION_UPDATE, true)
        }
        val openPendingIntent = PendingIntent.getActivity(
            context,
            UPDATE_NOTIFICATION_ID,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val notification = NotificationCompat.Builder(context, NotificationChannels.CHANNEL_CHAT)
            .setSmallIcon(R.drawable.ic_notification)
            .setColor(ContextCompat.getColor(context, R.color.brand_accent))
            .setContentTitle("second-bot 업데이트 v$versionName")
            .setContentText(body.ifBlank { "새 버전이 준비되었습니다. 탭하여 업데이트하세요." })
            .setStyle(
                NotificationCompat.BigTextStyle()
                    .bigText(body.ifBlank { "새 버전이 준비되었습니다. 탭하여 업데이트하세요." })
            )
            .setAutoCancel(true)
            .setContentIntent(openPendingIntent)
            .setPriority(NotificationCompat.PRIORITY_DEFAULT)
            .build()

        try {
            NotificationManagerCompat.from(context).notify(UPDATE_NOTIFICATION_ID, notification)
        } catch (_: SecurityException) {
        }
    }

    fun updateNotificationStatus(
        context: Context,
        notifId: Int,
        channelId: String,
        title: String,
        statusText: String,
        autoCancel: Boolean = true,
    ) {
        NotificationChannels.ensureAll(context)
        val notification = NotificationCompat.Builder(context, NotificationChannels.normalize(channelId))
            .setSmallIcon(R.drawable.ic_notification)
            .setColor(ContextCompat.getColor(context, R.color.brand_accent))
            .setContentTitle(title.ifBlank { "second-bot" })
            .setContentText(statusText)
            .setAutoCancel(autoCancel)
            .setOnlyAlertOnce(true)
            .build()
        try {
            NotificationManagerCompat.from(context).notify(notifId, notification)
        } catch (_: SecurityException) {
        }
    }

    fun cancelRoomNotification(context: Context, roomId: String) {
        if (roomId.isBlank()) return
        NotificationManagerCompat.from(context).cancel(notificationIdForRoom(roomId))
    }
}
