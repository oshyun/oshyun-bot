package app.oshyun.secondbrain

import android.content.Context

object AppPrefs {
    private const val PREFS_NAME = "oshyun_bot_prefs"
    private const val KEY_SERVER_URL = "server_url"
    private const val KEY_FCM_TOKEN = "fcm_token"
    private const val KEY_FCM_TOKEN_SYNCED = "fcm_token_synced"
    private const val KEY_NOTIFICATION_MODE = "notification_mode"
    private const val KEY_MASTER_WIDGET_SUMMARY = "master_widget_summary"
    private const val KEY_MASTER_WIDGET_BODY = "master_widget_body"
    private const val KEY_MASTER_WIDGET_BLOCKS = "master_widget_blocks_json"
    private const val KEY_MASTER_WIDGET_MSG_ID = "master_widget_message_id"
    private const val KEY_MASTER_WIDGET_TIME = "master_widget_time"
    private const val KEY_MASTER_WIDGET_STATUS = "master_widget_status"
    private const val KEY_MASTER_WIDGET_CHECKED_KEYS = "master_widget_checked_keys"
    private const val KEY_MASTER_WIDGET_EXPANDED_KEYS = "master_widget_expanded_keys"

    private fun prefs(context: Context) =
        context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    fun getServerUrl(context: Context): String {
        val stored = prefs(context).getString(KEY_SERVER_URL, null)?.trim().orEmpty()
        return stored.ifEmpty { BuildConfig.SERVER_URL }
    }

    fun getFcmToken(context: Context): String =
        prefs(context).getString(KEY_FCM_TOKEN, "") ?: ""

    fun setFcmToken(context: Context, token: String) {
        val clean = token.trim()
        val prev = getFcmToken(context)
        val editor = prefs(context).edit().putString(KEY_FCM_TOKEN, clean)
        if (clean != prev) {
            editor.putBoolean(KEY_FCM_TOKEN_SYNCED, false)
        }
        editor.apply()
    }

    fun isFcmTokenSynced(context: Context): Boolean =
        prefs(context).getBoolean(KEY_FCM_TOKEN_SYNCED, false)

    fun setFcmTokenSynced(context: Context, synced: Boolean) {
        prefs(context).edit().putBoolean(KEY_FCM_TOKEN_SYNCED, synced).apply()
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
        val messageId: String,
        val summary: String,
        val body: String,
        val blocksJson: String,
        val timeLabel: String,
        val statusText: String,
    )

    fun getMasterWidgetCache(context: Context): MasterWidgetCache {
        val p = prefs(context)
        return MasterWidgetCache(
            messageId = p.getString(KEY_MASTER_WIDGET_MSG_ID, "") ?: "",
            summary = p.getString(KEY_MASTER_WIDGET_SUMMARY, "") ?: "",
            body = p.getString(KEY_MASTER_WIDGET_BODY, "") ?: "",
            blocksJson = p.getString(KEY_MASTER_WIDGET_BLOCKS, "") ?: "",
            timeLabel = p.getString(KEY_MASTER_WIDGET_TIME, "") ?: "",
            statusText = p.getString(KEY_MASTER_WIDGET_STATUS, "") ?: "",
        )
    }

    fun setMasterWidgetCache(
        context: Context,
        messageId: String = "",
        summary: String,
        body: String,
        blocksJson: String = "",
        timeLabel: String,
        statusText: String = "",
    ) {
        val p = prefs(context)
        val prevMsgId = p.getString(KEY_MASTER_WIDGET_MSG_ID, "") ?: ""
        val prevBody = p.getString(KEY_MASTER_WIDGET_BODY, "") ?: ""
        val prevBlocks = p.getString(KEY_MASTER_WIDGET_BLOCKS, "") ?: ""
        val editor = p.edit()
            .putString(KEY_MASTER_WIDGET_MSG_ID, messageId)
            .putString(KEY_MASTER_WIDGET_SUMMARY, summary)
            .putString(KEY_MASTER_WIDGET_BODY, body)
            .putString(KEY_MASTER_WIDGET_BLOCKS, blocksJson)
            .putString(KEY_MASTER_WIDGET_TIME, timeLabel)
            .putString(KEY_MASTER_WIDGET_STATUS, statusText)
        // 새 메시지이거나 messageId가 비어 있어도 본문/블록이 달라지면 이전 토글 상태를 정리해 누적 방지
        val contentChanged = body != prevBody || blocksJson != prevBlocks
        val msgIdChanged = (messageId.isNotEmpty() && messageId != prevMsgId) ||
            (messageId.isEmpty() && prevMsgId.isNotEmpty())
        if (msgIdChanged || contentChanged) {
            editor.remove(KEY_MASTER_WIDGET_CHECKED_KEYS)
            editor.remove(KEY_MASTER_WIDGET_EXPANDED_KEYS)
        }
        editor.apply()
    }

    fun getWidgetCheckedKeys(context: Context): Set<String> =
        prefs(context).getStringSet(KEY_MASTER_WIDGET_CHECKED_KEYS, emptySet())?.toSet() ?: emptySet()

    fun toggleWidgetCheckedKey(context: Context, key: String): Boolean {
        if (key.isBlank()) return false
        val next = getWidgetCheckedKeys(context).toMutableSet()
        val nowChecked = if (next.contains(key)) {
            next.remove(key)
            false
        } else {
            next.add(key)
            true
        }
        prefs(context).edit().putStringSet(KEY_MASTER_WIDGET_CHECKED_KEYS, next).apply()
        return nowChecked
    }

    fun getWidgetExpandedKeys(context: Context): Set<String> =
        prefs(context).getStringSet(KEY_MASTER_WIDGET_EXPANDED_KEYS, emptySet())?.toSet() ?: emptySet()

    fun toggleWidgetExpandedKey(context: Context, key: String): Boolean {
        if (key.isBlank()) return false
        val next = getWidgetExpandedKeys(context).toMutableSet()
        val nowExpanded = if (next.contains(key)) {
            next.remove(key)
            false
        } else {
            next.add(key)
            true
        }
        prefs(context).edit().putStringSet(KEY_MASTER_WIDGET_EXPANDED_KEYS, next).apply()
        return nowExpanded
    }

    fun setMasterWidgetStatus(context: Context, statusText: String) {
        prefs(context).edit().putString(KEY_MASTER_WIDGET_STATUS, statusText).apply()
    }
}
