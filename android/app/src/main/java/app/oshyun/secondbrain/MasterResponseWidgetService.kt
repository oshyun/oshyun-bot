package app.oshyun.secondbrain

import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.graphics.Paint
import android.view.View
import android.widget.RemoteViews
import android.widget.RemoteViewsService
import org.json.JSONArray
import org.json.JSONObject

/**
 * 최근 마스터 응답 위젯의 네이티브 A2UI 카드 ListView를 공급하는 멀티 뷰타입 RemoteViewsService.
 * 지원 타입: text, callout, header, kv, metric, step(체크 토글), accordion(펼침 토글), actions(버튼 1~3개).
 */
class MasterResponseWidgetService : RemoteViewsService() {
    override fun onGetViewFactory(intent: Intent): RemoteViewsFactory =
        MasterResponseViewsFactory(applicationContext)
}

private data class WidgetActionBtn(
    val label: String,
    val payload: String,
    val style: String,
)

private sealed class WidgetRow {
    data class Text(val text: String) : WidgetRow()
    data class Callout(val tone: String, val title: String, val body: String, val tags: List<String>) : WidgetRow()
    data class Header(val title: String, val comp: String) : WidgetRow()
    data class Kv(val key: String, val value: String, val badge: String) : WidgetRow()
    data class Metric(val key: String, val value: String, val percent: Int?, val sub: String) : WidgetRow()
    data class Step(
        val keyId: String,
        val title: String,
        val desc: String,
        val badge: String,
        val sub: String,
        val checkable: Boolean,
    ) : WidgetRow()
    data class Accordion(val keyId: String, val title: String, val content: String) : WidgetRow()
    data class Actions(val buttons: List<WidgetActionBtn>) : WidgetRow()
}

private class MasterResponseViewsFactory(
    private val context: Context,
) : RemoteViewsService.RemoteViewsFactory {

    private var rows: List<WidgetRow> = emptyList()
    private var checkedKeys: Set<String> = emptySet()
    private var expandedKeys: Set<String> = emptySet()

    override fun onCreate() {
        loadFromCache()
    }

    override fun onDataSetChanged() {
        loadFromCache()
    }

    override fun onDestroy() {
        rows = emptyList()
    }

    override fun getCount(): Int = rows.size

    override fun getViewTypeCount(): Int = VIEW_TYPE_COUNT

    override fun getItemId(position: Int): Long = position.toLong()

    override fun hasStableIds(): Boolean = false

    override fun getLoadingView(): RemoteViews? = null

    override fun getViewAt(position: Int): RemoteViews {
        val row = rows.getOrNull(position) ?: WidgetRow.Text("")
        return when (row) {
            is WidgetRow.Text -> bindText(row)
            is WidgetRow.Callout -> bindCallout(row)
            is WidgetRow.Header -> bindHeader(row)
            is WidgetRow.Kv -> bindKv(row)
            is WidgetRow.Metric -> bindMetric(row)
            is WidgetRow.Step -> bindStep(row)
            is WidgetRow.Accordion -> bindAccordion(row)
            is WidgetRow.Actions -> bindActions(row)
        }
    }

    private fun openMasterFillIntent(): Intent = Intent().apply {
        putExtra(MasterResponseWidgetProvider.EXTRA_ITEM_ACTION, MasterResponseWidgetProvider.ITEM_ACTION_OPEN_MASTER)
        putExtra(NotificationHelper.EXTRA_ROOM_ID, WidgetIntents.MASTER_ROOM_ID)
    }

    private fun bindText(row: WidgetRow.Text): RemoteViews =
        RemoteViews(context.packageName, R.layout.widget_master_response_item).apply {
            setTextViewText(R.id.widget_master_item_text, row.text)
            setOnClickFillInIntent(R.id.widget_master_item_root, openMasterFillIntent())
        }

    private fun bindCallout(row: WidgetRow.Callout): RemoteViews =
        RemoteViews(context.packageName, R.layout.widget_a2ui_callout).apply {
            val bgRes = when (row.tone) {
                "info" -> R.drawable.widget_callout_info
                "warn" -> R.drawable.widget_callout_warn
                "danger" -> R.drawable.widget_callout_danger
                else -> R.drawable.widget_callout_tip
            }
            setInt(R.id.widget_callout_root, "setBackgroundResource", bgRes)

            if (row.title.isNotBlank()) {
                setTextViewText(R.id.widget_callout_title, row.title)
                setViewVisibility(R.id.widget_callout_title, View.VISIBLE)
            } else {
                setViewVisibility(R.id.widget_callout_title, View.GONE)
            }

            if (row.body.isNotBlank()) {
                setTextViewText(R.id.widget_callout_body, row.body)
                setViewVisibility(R.id.widget_callout_body, View.VISIBLE)
            } else {
                setViewVisibility(R.id.widget_callout_body, View.GONE)
            }

            if (row.tags.isNotEmpty()) {
                setTextViewText(R.id.widget_callout_tags, row.tags.joinToString("  ·  ") { "#$it" })
                setViewVisibility(R.id.widget_callout_tags, View.VISIBLE)
            } else {
                setViewVisibility(R.id.widget_callout_tags, View.GONE)
            }

            setOnClickFillInIntent(R.id.widget_callout_root, openMasterFillIntent())
        }

    private fun bindHeader(row: WidgetRow.Header): RemoteViews =
        RemoteViews(context.packageName, R.layout.widget_a2ui_header).apply {
            setTextViewText(R.id.widget_header_title, row.title)
            val compLabel = when (row.comp) {
                "kv" -> "요약"
                "metrics" -> "지표"
                "steps" -> "항목"
                else -> ""
            }
            if (compLabel.isNotEmpty()) {
                setTextViewText(R.id.widget_header_type, compLabel)
                setViewVisibility(R.id.widget_header_type, View.VISIBLE)
            } else {
                setViewVisibility(R.id.widget_header_type, View.GONE)
            }
            setOnClickFillInIntent(R.id.widget_header_root, openMasterFillIntent())
        }

    private fun bindKv(row: WidgetRow.Kv): RemoteViews =
        RemoteViews(context.packageName, R.layout.widget_a2ui_kv).apply {
            setTextViewText(R.id.widget_kv_key, row.key)
            setTextViewText(R.id.widget_kv_value, row.value)
            if (row.badge.isNotBlank()) {
                setTextViewText(R.id.widget_kv_badge, row.badge)
                setViewVisibility(R.id.widget_kv_badge, View.VISIBLE)
            } else {
                setViewVisibility(R.id.widget_kv_badge, View.GONE)
            }
            setOnClickFillInIntent(R.id.widget_kv_root, openMasterFillIntent())
        }

    private fun bindMetric(row: WidgetRow.Metric): RemoteViews =
        RemoteViews(context.packageName, R.layout.widget_a2ui_metric).apply {
            setTextViewText(R.id.widget_metric_key, row.key)
            setTextViewText(R.id.widget_metric_value, row.value)
            if (row.percent != null) {
                setProgressBar(R.id.widget_metric_bar, 100, row.percent.coerceIn(0, 100), false)
                setViewVisibility(R.id.widget_metric_bar, View.VISIBLE)
            } else {
                setViewVisibility(R.id.widget_metric_bar, View.GONE)
            }
            if (row.sub.isNotBlank()) {
                setTextViewText(R.id.widget_metric_sub, row.sub)
                setViewVisibility(R.id.widget_metric_sub, View.VISIBLE)
            } else {
                setViewVisibility(R.id.widget_metric_sub, View.GONE)
            }
            setOnClickFillInIntent(R.id.widget_metric_root, openMasterFillIntent())
        }

    private fun bindStep(row: WidgetRow.Step): RemoteViews =
        RemoteViews(context.packageName, R.layout.widget_a2ui_step).apply {
            val isChecked = row.checkable && checkedKeys.contains(row.keyId)
            setTextViewText(R.id.widget_step_title, row.title.ifBlank { row.desc })
            setInt(
                R.id.widget_step_title,
                "setPaintFlags",
                if (isChecked) Paint.STRIKE_THRU_TEXT_FLAG or Paint.ANTI_ALIAS_FLAG else Paint.ANTI_ALIAS_FLAG,
            )
            setTextColor(
                R.id.widget_step_title,
                if (isChecked) Color.parseColor("#71717A") else Color.parseColor("#18181B"),
            )

            if (row.checkable) {
                setImageViewResource(
                    R.id.widget_step_check,
                    if (isChecked) R.drawable.ic_widget_check_on else R.drawable.ic_widget_check_off,
                )
                setViewVisibility(R.id.widget_step_check, View.VISIBLE)
            } else {
                setViewVisibility(R.id.widget_step_check, View.GONE)
            }

            if (row.badge.isNotBlank()) {
                setTextViewText(R.id.widget_step_badge, row.badge)
                setViewVisibility(R.id.widget_step_badge, View.VISIBLE)
            } else {
                setViewVisibility(R.id.widget_step_badge, View.GONE)
            }

            if (row.sub.isNotBlank()) {
                setTextViewText(R.id.widget_step_sub, row.sub)
                setViewVisibility(R.id.widget_step_sub, View.VISIBLE)
            } else {
                setViewVisibility(R.id.widget_step_sub, View.GONE)
            }

            if (row.desc.isNotBlank() && row.title.isNotBlank()) {
                setTextViewText(R.id.widget_step_desc, row.desc)
                setViewVisibility(R.id.widget_step_desc, View.VISIBLE)
            } else {
                setViewVisibility(R.id.widget_step_desc, View.GONE)
            }

            val fillIntent = if (row.checkable) {
                Intent().apply {
                    putExtra(
                        MasterResponseWidgetProvider.EXTRA_ITEM_ACTION,
                        MasterResponseWidgetProvider.ITEM_ACTION_TOGGLE_STEP,
                    )
                    putExtra(MasterResponseWidgetProvider.EXTRA_ITEM_KEY, row.keyId)
                }
            } else {
                openMasterFillIntent()
            }
            setOnClickFillInIntent(R.id.widget_step_root, fillIntent)
        }

    private fun bindAccordion(row: WidgetRow.Accordion): RemoteViews =
        RemoteViews(context.packageName, R.layout.widget_a2ui_accordion).apply {
            val isExpanded = expandedKeys.contains(row.keyId)
            setTextViewText(R.id.widget_accordion_title, row.title)
            setImageViewResource(
                R.id.widget_accordion_chevron,
                if (isExpanded) R.drawable.ic_widget_chevron_up else R.drawable.ic_widget_chevron_down,
            )
            if (isExpanded && row.content.isNotBlank()) {
                setTextViewText(R.id.widget_accordion_content, row.content)
                setViewVisibility(R.id.widget_accordion_content, View.VISIBLE)
            } else {
                setViewVisibility(R.id.widget_accordion_content, View.GONE)
            }
            val fillIntent = Intent().apply {
                putExtra(
                    MasterResponseWidgetProvider.EXTRA_ITEM_ACTION,
                    MasterResponseWidgetProvider.ITEM_ACTION_TOGGLE_ACCORDION,
                )
                putExtra(MasterResponseWidgetProvider.EXTRA_ITEM_KEY, row.keyId)
            }
            setOnClickFillInIntent(R.id.widget_accordion_root, fillIntent)
        }

    private fun bindActions(row: WidgetRow.Actions): RemoteViews =
        RemoteViews(context.packageName, R.layout.widget_a2ui_actions).apply {
            val btnIds = intArrayOf(
                R.id.widget_action_btn_0,
                R.id.widget_action_btn_1,
                R.id.widget_action_btn_2,
            )
            btnIds.forEachIndexed { idx, viewId ->
                val btn = row.buttons.getOrNull(idx)
                if (btn == null) {
                    setViewVisibility(viewId, View.GONE)
                    return@forEachIndexed
                }
                setTextViewText(viewId, btn.label)
                when (btn.style) {
                    "accent" -> {
                        setInt(viewId, "setBackgroundResource", R.drawable.widget_btn_emerald)
                        setTextColor(viewId, Color.WHITE)
                    }
                    "danger" -> {
                        setInt(viewId, "setBackgroundResource", R.drawable.widget_btn_danger)
                        setTextColor(viewId, Color.parseColor("#DC2626"))
                    }
                    else -> {
                        setInt(viewId, "setBackgroundResource", R.drawable.widget_a2ui_card_row)
                        setTextColor(viewId, Color.parseColor("#18181B"))
                    }
                }
                setViewVisibility(viewId, View.VISIBLE)
                val fillIntent = Intent().apply {
                    putExtra(
                        MasterResponseWidgetProvider.EXTRA_ITEM_ACTION,
                        MasterResponseWidgetProvider.ITEM_ACTION_SEND,
                    )
                    putExtra(MasterResponseWidgetProvider.EXTRA_ACTION_PAYLOAD, btn.payload)
                    putExtra(MasterResponseWidgetProvider.EXTRA_ACTION_LABEL, btn.label)
                }
                setOnClickFillInIntent(viewId, fillIntent)
            }
        }

    private fun loadFromCache() {
        val cache = AppPrefs.getMasterWidgetCache(context)
        val items = AppPrefs.parseMasterWidgetItems(cache)
        val safeIndex = if (items.isEmpty()) 0 else cache.pageIndex.coerceIn(0, items.size - 1)
        val active = items.getOrNull(safeIndex)
        checkedKeys = AppPrefs.getWidgetCheckedKeys(context)
        expandedKeys = AppPrefs.getWidgetExpandedKeys(context)
        if (active == null) {
            rows = emptyList()
            return
        }
        val msgPrefix = active.messageId.ifBlank {
            "${active.body.hashCode()}_${active.blocksJson.hashCode()}"
        }

        val parsedRows = parseBlocksJson(active.blocksJson, msgPrefix)
        rows = if (parsedRows.isNotEmpty()) {
            parsedRows
        } else {
            val fallback = active.body.ifBlank { active.summary }.trim()
            if (fallback.isEmpty()) {
                emptyList()
            } else {
                fallback
                    .replace("\r\n", "\n")
                    .split("\n")
                    .map { it.trimEnd() }
                    .filter { it.isNotBlank() }
                    .map { WidgetRow.Text(it) }
            }
        }
    }

    private fun parseBlocksJson(rawJson: String, msgPrefix: String): List<WidgetRow> {
        if (rawJson.isBlank()) return emptyList()
        return runCatching {
            val arr = JSONArray(rawJson)
            buildList {
                for (i in 0 until arr.length()) {
                    val obj = arr.optJSONObject(i) ?: continue
                    val row = parseBlockObject(obj, msgPrefix, i) ?: continue
                    add(row)
                }
            }
        }.getOrDefault(emptyList())
    }

    private fun parseBlockObject(obj: JSONObject, msgPrefix: String, index: Int): WidgetRow? {
        return when (obj.optString("type").trim().lowercase()) {
            "text" -> {
                val t = obj.optString("text").trim()
                if (t.isNotEmpty()) WidgetRow.Text(t) else null
            }
            "callout" -> {
                val tagsArr = obj.optJSONArray("tags")
                val tags = buildList {
                    if (tagsArr != null) {
                        for (j in 0 until tagsArr.length()) {
                            val tag = tagsArr.optString(j).trim()
                            if (tag.isNotEmpty()) add(tag)
                        }
                    }
                }
                WidgetRow.Callout(
                    tone = obj.optString("tone", "tip").trim().lowercase(),
                    title = obj.optString("title").trim(),
                    body = obj.optString("body").trim(),
                    tags = tags,
                )
            }
            "header" -> {
                val title = obj.optString("title").trim()
                if (title.isNotEmpty()) WidgetRow.Header(title, obj.optString("comp").trim().lowercase()) else null
            }
            "kv" -> WidgetRow.Kv(
                key = obj.optString("k").trim(),
                value = obj.optString("v").trim(),
                badge = obj.optString("badge").trim(),
            )
            "metric" -> {
                val p = if (obj.has("p") && !obj.isNull("p")) obj.optInt("p") else null
                WidgetRow.Metric(
                    key = obj.optString("k").trim(),
                    value = obj.optString("v").trim(),
                    percent = p,
                    sub = obj.optString("sub").trim(),
                )
            }
            "step" -> {
                val id = obj.optString("id").trim().ifEmpty { "s$index" }
                WidgetRow.Step(
                    keyId = "$msgPrefix:$id",
                    title = obj.optString("k").trim(),
                    desc = obj.optString("v").trim(),
                    badge = obj.optString("badge").trim(),
                    sub = obj.optString("sub").trim(),
                    checkable = obj.optBoolean("checkable", false),
                )
            }
            "accordion" -> {
                val id = obj.optString("id").trim().ifEmpty { "a$index" }
                WidgetRow.Accordion(
                    keyId = "$msgPrefix:$id",
                    title = obj.optString("title").trim().ifEmpty { "상세 내용" },
                    content = obj.optString("content").trim(),
                )
            }
            "actions" -> {
                val btnsArr = obj.optJSONArray("btns") ?: return null
                val btns = buildList {
                    for (j in 0 until minOf(btnsArr.length(), 3)) {
                        val b = btnsArr.optJSONObject(j) ?: continue
                        val lbl = b.optString("lbl").trim()
                        val payload = b.optString("payload").trim()
                        if (lbl.isNotEmpty() && payload.isNotEmpty()) {
                            add(WidgetActionBtn(lbl, payload, b.optString("style", "default").trim().lowercase()))
                        }
                    }
                }
                if (btns.isNotEmpty()) WidgetRow.Actions(btns) else null
            }
            else -> null
        }
    }

    companion object {
        private const val VIEW_TYPE_COUNT = 8
    }
}
