package app.oshyun.secondbrain

import android.app.NotificationChannel
import android.app.NotificationChannelGroup
import android.app.NotificationManager
import android.content.Context
import android.media.AudioAttributes
import android.media.RingtoneManager
import android.os.Build

object NotificationChannels {
    const val GROUP_ID = "oshyun_group"

    const val CHANNEL_CHAT = "oshyun_chat"
    const val CHANNEL_MASTER = "oshyun_master"
    const val CHANNEL_ERROR = "oshyun_error"
    const val CHANNEL_DIGEST = "oshyun_digest"
    const val CHANNEL_PROGRESS = "oshyun_progress"

    val VALID_CHANNELS = setOf(
        CHANNEL_CHAT,
        CHANNEL_MASTER,
        CHANNEL_ERROR,
        CHANNEL_DIGEST,
        CHANNEL_PROGRESS,
    )

    fun normalize(raw: String?): String {
        val candidate = raw?.trim().orEmpty()
        return if (candidate in VALID_CHANNELS) candidate else CHANNEL_CHAT
    }

    fun ensureAll(context: Context) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

        nm.createNotificationChannelGroup(
            NotificationChannelGroup(GROUP_ID, "second-bot 알림")
        )

        val defaultSound = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION)
        val audioAttrs = AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_NOTIFICATION)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
            .build()

        val chat = NotificationChannel(
            CHANNEL_CHAT,
            "일반 답변",
            NotificationManager.IMPORTANCE_DEFAULT
        ).apply {
            description = "일반 대화방의 AI 답변 완료 알림"
            group = GROUP_ID
            enableVibration(true)
            vibrationPattern = longArrayOf(0, 140)
            setSound(defaultSound, audioAttrs)
        }

        val master = NotificationChannel(
            CHANNEL_MASTER,
            "마스터 · 하위 에이전트",
            NotificationManager.IMPORTANCE_HIGH
        ).apply {
            description = "마스터 보고 및 위임된 하위 에이전트 완료 알림"
            group = GROUP_ID
            enableVibration(true)
            vibrationPattern = longArrayOf(0, 120, 80, 120)
            setSound(defaultSound, audioAttrs)
        }

        val error = NotificationChannel(
            CHANNEL_ERROR,
            "오류 · 주의",
            NotificationManager.IMPORTANCE_HIGH
        ).apply {
            description = "작업 실패, 타임아웃 등 긴급 오류 알림"
            group = GROUP_ID
            enableVibration(true)
            vibrationPattern = longArrayOf(0, 220, 100, 220, 100, 220)
            setSound(defaultSound, audioAttrs)
        }

        val digest = NotificationChannel(
            CHANNEL_DIGEST,
            "정기 다이제스트",
            NotificationManager.IMPORTANCE_LOW
        ).apply {
            description = "정기 스케줄 요약 및 리포트 알림"
            group = GROUP_ID
            enableVibration(false)
        }

        val progress = NotificationChannel(
            CHANNEL_PROGRESS,
            "응답 생성 중",
            NotificationManager.IMPORTANCE_LOW
        ).apply {
            description = "AI가 답변을 만드는 동안 표시되는 무음 진행 알림"
            group = GROUP_ID
            enableVibration(false)
            setSound(null, null)
            setShowBadge(false)
        }

        nm.createNotificationChannels(listOf(chat, master, error, digest, progress))
    }
}
