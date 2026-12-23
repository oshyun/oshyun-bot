package org.duckdns.oshyun.bot

import android.content.Context

object AppPrefs {
    private const val PREFS_NAME = "oshyun_bot_prefs"
    private const val KEY_SERVER_URL = "server_url"
    private const val KEY_FCM_TOKEN = "fcm_token"
    private const val KEY_NOTIFICATION_MODE = "notification_mode"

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
}
