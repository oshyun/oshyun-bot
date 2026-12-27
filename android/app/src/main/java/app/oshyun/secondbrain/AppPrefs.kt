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
    private const val KEY_MASTER_WIDGET_CREATED_AT = "master_widget_created_at_sec"
    private const val KEY_MASTER_WIDGET_ITEMS = "master_widget_items_json"
    private const val KEY_MASTER_WIDGET_PAGE_INDEX = "master_widget_page_index"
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

    data class MasterWidgetItem(
        val messageId: String,
        val summary: String,
        val body: String,
        val blocksJson: String,
        val timeLabel: String,
        val createdAtSec: Double = 0.0,
        val question: String = "",
    )

    data class MasterWidgetCache(
        val messageId: String,
        val summary: String,
        val body: String,
        val blocksJson: String,
        val timeLabel: String,
        val createdAtSec: Double = 0.0,
        val itemsJson: String,
        val pageIndex: Int,
        val statusText: String,
    )

    fun parseMasterWidgetItems(cache: MasterWidgetCache): List<MasterWidgetItem> {
        val raw = cache.itemsJson.trim()
        if (raw.isNotEmpty()) {
            val parsed = runCatching {
                val arr = org.json.JSONArray(raw)
                buildList {
                    for (i in 0 until arr.length()) {
                        val obj = arr.optJSONObject(i) ?: continue
                        val msgId = if (obj.has("messageId") && !obj.isNull("messageId")) {
                            obj.optString("messageId", "").trim()
                        } else {
                            ""
                        }
                        val summary = obj.optString("summary", "").trim()
                        val body = obj.optString("body", "").trim().ifEmpty { summary }
                        val blocksJson = obj.optJSONArray("blocks")?.toString() ?: ""
                        val timeLabel = obj.optString("createdAtLabel", "").trim()
                        val rawCreatedAt = obj.optDouble("createdAt", 0.0)
                        val createdAtSec = if (rawCreatedAt.isFinite() && rawCreatedAt > 0.0) rawCreatedAt else 0.0
                        val question = obj.optString("question", "").trim()
                        if (body.isNotEmpty() || blocksJson.isNotEmpty()) {
                            add(
                                MasterWidgetItem(
                                    messageId = msgId,
                                    summary = summary,
                                    body = body,
                                    blocksJson = blocksJson,
                                    timeLabel = timeLabel,
                                    createdAtSec = createdAtSec,
                                    question = question,
                                ),
                            )
                        }
                    }
                }
            }.getOrDefault(emptyList())
            if (parsed.isNotEmpty()) return parsed
        }
        val legacyBody = cache.body.trim().ifEmpty { cache.summary.trim() }
        return if (legacyBody.isNotEmpty() || cache.blocksJson.isNotBlank()) {
            listOf(
                MasterWidgetItem(
                    messageId = cache.messageId,
                    summary = cache.summary,
                    body = legacyBody,
                    blocksJson = cache.blocksJson,
                    timeLabel = cache.timeLabel,
                    createdAtSec = cache.createdAtSec,
                ),
            )
        } else {
            emptyList()
        }
    }

    fun getMasterWidgetCache(context: Context): MasterWidgetCache {
        val p = prefs(context)
        return MasterWidgetCache(
            messageId = p.getString(KEY_MASTER_WIDGET_MSG_ID, "") ?: "",
            summary = p.getString(KEY_MASTER_WIDGET_SUMMARY, "") ?: "",
            body = p.getString(KEY_MASTER_WIDGET_BODY, "") ?: "",
            blocksJson = p.getString(KEY_MASTER_WIDGET_BLOCKS, "") ?: "",
            timeLabel = p.getString(KEY_MASTER_WIDGET_TIME, "") ?: "",
            createdAtSec = p.getLong(KEY_MASTER_WIDGET_CREATED_AT, 0L).let { Double.fromBits(it) }.takeIf { it.isFinite() && it > 0.0 } ?: 0.0,
            itemsJson = p.getString(KEY_MASTER_WIDGET_ITEMS, "") ?: "",
            pageIndex = p.getInt(KEY_MASTER_WIDGET_PAGE_INDEX, 0).coerceAtLeast(0),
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
        createdAtSec: Double = 0.0,
        itemsJson: String = "",
        resetPage: Boolean = true,
        statusText: String = "",
    ) {
        val p = prefs(context)
        val prevMsgId = p.getString(KEY_MASTER_WIDGET_MSG_ID, "") ?: ""
        val prevBody = p.getString(KEY_MASTER_WIDGET_BODY, "") ?: ""
        val prevBlocks = p.getString(KEY_MASTER_WIDGET_BLOCKS, "") ?: ""
        val validCreatedAt = if (createdAtSec.isFinite() && createdAtSec > 0.0) createdAtSec else 0.0
        val editor = p.edit()
            .putString(KEY_MASTER_WIDGET_MSG_ID, messageId)
            .putString(KEY_MASTER_WIDGET_SUMMARY, summary)
            .putString(KEY_MASTER_WIDGET_BODY, body)
            .putString(KEY_MASTER_WIDGET_BLOCKS, blocksJson)
            .putString(KEY_MASTER_WIDGET_TIME, timeLabel)
            .putLong(KEY_MASTER_WIDGET_CREATED_AT, validCreatedAt.toRawBits())
            .putString(KEY_MASTER_WIDGET_ITEMS, itemsJson)
            .putString(KEY_MASTER_WIDGET_STATUS, statusText)
        if (resetPage) {
            editor.putInt(KEY_MASTER_WIDGET_PAGE_INDEX, 0)
        }
        // items 목록이 없는 구버전 캐시이거나 목록이 완전히 비워지면 이전 토글 상태를 정리한다.
        // items 목록이 있을 때는 여전히 남아 있는 messageId의 체크/펼침 상태를 보존한다.
        val parsedNewItems = parseMasterWidgetItems(
            MasterWidgetCache(messageId, summary, body, blocksJson, timeLabel, validCreatedAt, itemsJson, 0, statusText),
        )
        if (parsedNewItems.isEmpty()) {
            editor.remove(KEY_MASTER_WIDGET_CHECKED_KEYS)
            editor.remove(KEY_MASTER_WIDGET_EXPANDED_KEYS)
        } else if (itemsJson.isBlank()) {
            val contentChanged = body != prevBody || blocksJson != prevBlocks
            val msgIdChanged = (messageId.isNotEmpty() && messageId != prevMsgId) ||
                (messageId.isEmpty() && prevMsgId.isNotEmpty())
            if (msgIdChanged || contentChanged) {
                editor.remove(KEY_MASTER_WIDGET_CHECKED_KEYS)
                editor.remove(KEY_MASTER_WIDGET_EXPANDED_KEYS)
            }
        } else {
            val validPrefixes = parsedNewItems.mapNotNull { item ->
                item.messageId.takeIf { it.isNotBlank() }?.let { "$it:" }
            }
            if (validPrefixes.isNotEmpty()) {
                val checked = getWidgetCheckedKeys(context).filter { key -> validPrefixes.any { key.startsWith(it) } }.toSet()
                val expanded = getWidgetExpandedKeys(context).filter { key -> validPrefixes.any { key.startsWith(it) } }.toSet()
                editor.putStringSet(KEY_MASTER_WIDGET_CHECKED_KEYS, checked)
                editor.putStringSet(KEY_MASTER_WIDGET_EXPANDED_KEYS, expanded)
            }
        }
        editor.apply()
    }

    fun setMasterWidgetPageIndex(context: Context, index: Int) {
        prefs(context).edit().putInt(KEY_MASTER_WIDGET_PAGE_INDEX, index.coerceAtLeast(0)).apply()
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
