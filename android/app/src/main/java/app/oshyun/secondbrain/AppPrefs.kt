package app.oshyun.secondbrain

import android.content.Context

object AppPrefs {
    private const val PREFS_NAME = "oshyun_bot_prefs"
    private const val KEY_SERVER_URL = "server_url"
    private const val KEY_FCM_TOKEN = "fcm_token"
    private const val KEY_NOTIFICATION_MODE = "notification_mode"
    private const val KEY_MASTER_WIDGET_SUMMARY = "master_widget_summary"
    private const val KEY_MASTER_WIDGET_BODY = "master_widget_body"
    private const val KEY_MASTER_WIDGET_TIME = "master_widget_time"
    private const val KEY_MASTER_WIDGET_STATUS = "master_widget_status"

    private fun prefs(context: Context) =
        context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    fun getServerUrl(context: Context): String {
        val stored = prefs(context).getString(KEY_SERVER_URL, null)?.trim().orEmpty()
        return stored.ifEmpty { BuildConfig.SERVER_URL }
    }

    fun getFcmToken(context: Context): String =
        prefs(context).getString(KEY_FCM_TOKEN, "") ?: ""

    fun setFcmToken(context: Context, token: String) {
        prefs(context).edit().putString(KEY_FCM_TOKEN, token.trim()).apply()
    }

    fun getNotificationMode(context: Context): String {
        val mode = prefs(context).getString(KEY_NOTIFICATION_MODE, "background") ?: "background"
        return if (mode == "always" || mode == "off" || mode == "background") mode else "background"
    }

    fun setNotificationMode(context: Context, mode: String) {
        val normalized = when (mode.trim().lowercase()) {
            "always" -> "always"
            "off" -> "off"
            else -> "background"
        }
        prefs(context).edit().putString(KEY_NOTIFICATION_MODE, normalized).apply()
    }

    data class MasterWidgetCache(
        val summary: String,
        val body: String,
        val timeLabel: String,
        val statusText: String,
    )

    fun getMasterWidgetCache(context: Context): MasterWidgetCache {
        val p = prefs(context)
        return MasterWidgetCache(
            summary = p.getString(KEY_MASTER_WIDGET_SUMMARY, "") ?: "",
            body = p.getString(KEY_MASTER_WIDGET_BODY, "") ?: "",
            timeLabel = p.getString(KEY_MASTER_WIDGET_TIME, "") ?: "",
            statusText = p.getString(KEY_MASTER_WIDGET_STATUS, "") ?: "",
        )
    }

    fun setMasterWidgetCache(
        context: Context,
        summary: String,
        body: String,
        timeLabel: String,
        statusText: String = "",
    ) {
        prefs(context).edit()
            .putString(KEY_MASTER_WIDGET_SUMMARY, summary)
            .putString(KEY_MASTER_WIDGET_BODY, body)
            .putString(KEY_MASTER_WIDGET_TIME, timeLabel)
            .putString(KEY_MASTER_WIDGET_STATUS, statusText)
            .apply()
    }

    fun setMasterWidgetStatus(context: Context, statusText: String) {
        prefs(context).edit().putString(KEY_MASTER_WIDGET_STATUS, statusText).apply()
    }
}
