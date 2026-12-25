package app.oshyun.secondbrain

import android.app.PendingIntent
import android.content.Context
import android.content.Intent

/**
 * 홈 화면 위젯에서 MainActivity의 특정 방/음성 모드로 진입하기 위한 PendingIntent 팩토리.
 */
object WidgetIntents {
    const val EXTRA_ACTION_VOICE = "extra_action_voice"

    fun createLaunchPendingIntent(
        context: Context,
        requestCode: Int,
        roomId: String? = null,
        voiceShortcut: Boolean = false,
    ): PendingIntent {
        val intent = Intent(context, MainActivity::class.java).apply {
            action = Intent.ACTION_VIEW
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or
                Intent.FLAG_ACTIVITY_CLEAR_TOP or
                Intent.FLAG_ACTIVITY_SINGLE_TOP
            if (!roomId.isNullOrBlank()) {
                putExtra(NotificationHelper.EXTRA_ROOM_ID, roomId)
            }
            if (voiceShortcut) {
                putExtra(EXTRA_ACTION_VOICE, "true")
            }
        }
        return PendingIntent.getActivity(
            context,
            requestCode,
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }
}
