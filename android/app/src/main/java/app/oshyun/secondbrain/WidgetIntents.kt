package app.oshyun.secondbrain

import android.app.PendingIntent
import android.content.Context
import android.content.Intent

/**
 * 홈 화면 위젯에서 MainActivity의 특정 방/음성 모드로 진입하기 위한 PendingIntent 팩토리.
 */
object WidgetIntents {
    const val EXTRA_ACTION_VOICE = "extra_action_voice"
    const val VOICE_LAUNCHER_ALIAS_SUFFIX = ".VoiceLauncherAlias"
    const val MASTER_ROOM_ID = "__core__"

    fun isVoiceLaunchIntent(intent: Intent?): Boolean {
        if (intent == null) return false
        val voiceExtra = intent.getStringExtra(EXTRA_ACTION_VOICE)
        if (voiceExtra == "true" || intent.getBooleanExtra(EXTRA_ACTION_VOICE, false)) {
            return true
        }
        val componentName = intent.component?.className.orEmpty()
        if (componentName.endsWith(VOICE_LAUNCHER_ALIAS_SUFFIX)) {
            return true
        }
        if (intent.action == Intent.ACTION_VIEW) {
            val data = intent.data
            if (data != null) {
                if (data.scheme == "oshyun" && data.host == "voice") return true
                val path = data.path.orEmpty()
                if (path == "/voice" || path == "/voice/") return true
                val voiceParam = data.getQueryParameter("voice")
                if (voiceParam == "1" || voiceParam == "true") return true
            }
        }
        return false
    }

    fun extractRoomIdFromIntent(intent: Intent?): String {
        if (intent == null) return ""
        if (isVoiceLaunchIntent(intent)) return MASTER_ROOM_ID
        val extraRoom = intent.getStringExtra(NotificationHelper.EXTRA_ROOM_ID).orEmpty().trim()
        if (extraRoom.isNotEmpty()) return extraRoom
        if (intent.action == Intent.ACTION_VIEW) {
            return intent.data?.getQueryParameter("room").orEmpty().trim()
        }
        return ""
    }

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
