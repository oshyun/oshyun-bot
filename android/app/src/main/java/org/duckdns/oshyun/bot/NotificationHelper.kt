package org.duckdns.oshyun.bot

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
    const val KEY_TEXT_REPLY = "key_text_reply"

    fun notificationIdForRoom(roomId: String): Int {
        val key = roomId.ifBlank { "__default__" }
        return (key.hashCode() and 0x7fffffff).coerceAtLeast(1)
    }

    fun showMessageNotification(
        context: Context,
        title: String,
        body: String,
        roomId: String,
        channelId: String,
        isError: Boolean = false,
    ) {
        NotificationChannels.ensureAll(context)
        val resolvedChannel = if (isError) {
            NotificationChannels.CHANNEL_ERROR
        } else {
            NotificationChannels.normalize(channelId)
        }
        val notifId = notificationIdForRoom(roomId)

        // 알림 탭 시 MainActivity로 이동하고 해당 대화방 즉시 열기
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

        // 인라인 빠른 답장 (Android 12+ 대응: 명시적 Intent + FLAG_MUTABLE)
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
            .setContentTitle(title.ifBlank { "oshyun-bot" })
            .setContentText(body.ifBlank { "답변이 도착했습니다." })
            .setStyle(NotificationCompat.BigTextStyle().bigText(body.ifBlank { "답변이 도착했습니다." }))
            .setAutoCancel(true)
            .setContentIntent(openPendingIntent)
            .addAction(replyAction)
            .setCategory(if (isError) NotificationCompat.CATEGORY_ERROR else NotificationCompat.CATEGORY_MESSAGE)
            .setGroup("oshyun_room_${roomId.ifBlank { "default" }}")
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
            // POST_NOTIFICATIONS 미허용 상태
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
            .setContentTitle(title.ifBlank { "oshyun-bot" })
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
