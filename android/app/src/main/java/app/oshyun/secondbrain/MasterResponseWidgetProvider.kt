package app.oshyun.secondbrain

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.View
import android.widget.RemoteViews
import android.widget.Toast
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicLong

/**
 * 자유 리사이즈(소형~대형) 가능한 '최근 마스터 응답' 홈 화면 위젯.
 * - 네이티브 A2UI 멀티 뷰타입 카드(callout/kv/metrics/steps/accordion/actions) 스크롤 렌더링
 * - steps 체크 토글, accordion 펼침/접힘 토글, actions 버튼 즉시 전송 지원
 * - 작은 크기에서는 하단 액션 바를 숨겨 본문 공간 확보
 */
class MasterResponseWidgetProvider : AppWidgetProvider() {

    override fun onUpdate(
        context: Context,
        appWidgetManager: AppWidgetManager,
        appWidgetIds: IntArray,
    ) {
        updateWidgets(context, appWidgetManager, appWidgetIds)
        refreshAllAsync(context)
    }

    override fun onAppWidgetOptionsChanged(
        context: Context,
        appWidgetManager: AppWidgetManager,
        appWidgetId: Int,
        newOptions: Bundle,
    ) {
        super.onAppWidgetOptionsChanged(context, appWidgetManager, appWidgetId, newOptions)
        updateWidgets(context, appWidgetManager, intArrayOf(appWidgetId))
    }

    override fun onReceive(context: Context, intent: Intent) {
        super.onReceive(context, intent)
        val appCtx = context.applicationContext
        when (intent.action) {
            ACTION_REFRESH -> {
                val pendingResult = goAsync()
                widgetScope.launch {
                    try {
                        fetchAndRender(appCtx)
                    } finally {
                        pendingResult.finish()
                    }
                }
            }
            ACTION_PREV_PAGE -> switchPage(appCtx, delta = -1)
            ACTION_NEXT_PAGE -> switchPage(appCtx, delta = +1)
            ACTION_JUMP_PAGE -> {
                val targetIndex = intent.getIntExtra(EXTRA_PAGE_INDEX, 0)
                setPage(appCtx, targetIndex)
            }
            ACTION_ITEM_CLICK -> handleItemClick(appCtx, intent)
        }
    }

    private fun handleItemClick(context: Context, intent: Intent) {
        val itemAction = intent.getStringExtra(EXTRA_ITEM_ACTION).orEmpty()
        when (itemAction) {
            ITEM_ACTION_TOGGLE_STEP -> {
                val key = intent.getStringExtra(EXTRA_ITEM_KEY).orEmpty()
                if (key.isNotEmpty()) {
                    AppPrefs.toggleWidgetCheckedKey(context, key)
                    notifyListChanged(context)
                }
            }
            ITEM_ACTION_TOGGLE_ACCORDION -> {
                val key = intent.getStringExtra(EXTRA_ITEM_KEY).orEmpty()
                if (key.isNotEmpty()) {
                    AppPrefs.toggleWidgetExpandedKey(context, key)
                    notifyListChanged(context)
                }
            }
            ITEM_ACTION_SEND -> {
                val payload = intent.getStringExtra(EXTRA_ACTION_PAYLOAD).orEmpty()
                val label = intent.getStringExtra(EXTRA_ACTION_LABEL).orEmpty()
                if (payload.isBlank()) return
                if (!inFlightSendPayloads.add(payload)) return
                val pendingResult = goAsync()
                widgetScope.launch {
                    try {
                        val serverUrl = AppPrefs.getServerUrl(context)
                        val ok = ServerApiClient.sendQuickReply(serverUrl, WidgetIntents.MASTER_ROOM_ID, payload)
                        withContext(Dispatchers.Main) {
                            if (ok) {
                                val msg = if (label.isNotBlank()) "전송됨: $label" else "마스터로 전송되었습니다."
                                Toast.makeText(context, msg, Toast.LENGTH_SHORT).show()
                            } else {
                                Toast.makeText(context, "전송 실패 — 마스터 방을 엽니다.", Toast.LENGTH_SHORT).show()
                                openMasterRoom(context)
                            }
                        }
                    } finally {
                        inFlightSendPayloads.remove(payload)
                        pendingResult.finish()
                    }
                }
            }
            else -> openMasterRoom(context)
        }
    }

    private fun openMasterRoom(context: Context) {
        val openIntent = Intent(context, MainActivity::class.java).apply {
            action = Intent.ACTION_VIEW
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or
                Intent.FLAG_ACTIVITY_CLEAR_TOP or
                Intent.FLAG_ACTIVITY_SINGLE_TOP
            putExtra(NotificationHelper.EXTRA_ROOM_ID, WidgetIntents.MASTER_ROOM_ID)
        }
        runCatching { context.startActivity(openIntent) }
    }

    companion object {
        const val ACTION_REFRESH = "app.oshyun.secondbrain.ACTION_REFRESH_MASTER_WIDGET"
        const val ACTION_ITEM_CLICK = "app.oshyun.secondbrain.ACTION_MASTER_WIDGET_ITEM_CLICK"
        const val ACTION_PREV_PAGE = "app.oshyun.secondbrain.ACTION_MASTER_WIDGET_PREV_PAGE"
        const val ACTION_NEXT_PAGE = "app.oshyun.secondbrain.ACTION_MASTER_WIDGET_NEXT_PAGE"
        const val ACTION_JUMP_PAGE = "app.oshyun.secondbrain.ACTION_MASTER_WIDGET_JUMP_PAGE"
        const val EXTRA_PAGE_INDEX = "extra_widget_page_index"
        const val EXTRA_ITEM_ACTION = "extra_widget_item_action"
        const val EXTRA_ITEM_KEY = "extra_widget_item_key"
        const val EXTRA_ACTION_PAYLOAD = "extra_widget_action_payload"
        const val EXTRA_ACTION_LABEL = "extra_widget_action_label"

        const val ITEM_ACTION_OPEN_MASTER = "open_master"
        const val ITEM_ACTION_TOGGLE_STEP = "toggle_step"
        const val ITEM_ACTION_TOGGLE_ACCORDION = "toggle_accordion"
        const val ITEM_ACTION_SEND = "action_send"

        private const val REQ_OPEN_MASTER = 3001
        private const val REQ_VOICE = 3002
        private const val REQ_REFRESH = 3003
        private const val REQ_LIST_TEMPLATE = 3004
        private const val REQ_PREV_PAGE = 3005
        private const val REQ_NEXT_PAGE = 3006
        private const val REQ_JUMP_PAGE_BASE = 3010
        private const val MAX_DOT_INDICATORS = 5
        private const val COMPACT_HEIGHT_THRESHOLD_DP = 140

        private val widgetScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        private val fetchSeq = AtomicLong(0L)
        private val fetchMutex = Mutex()
        private val inFlightSendPayloads = ConcurrentHashMap.newKeySet<String>()

        fun refreshAllAsync(context: Context) {
            val appCtx = context.applicationContext
            val manager = AppWidgetManager.getInstance(appCtx)
            val ids = manager.getAppWidgetIds(ComponentName(appCtx, MasterResponseWidgetProvider::class.java))
            if (ids.isEmpty()) return
            widgetScope.launch {
                fetchAndRender(appCtx)
            }
        }

        private fun notifyListChanged(context: Context) {
            val manager = AppWidgetManager.getInstance(context)
            val ids = manager.getAppWidgetIds(ComponentName(context, MasterResponseWidgetProvider::class.java))
            if (ids.isNotEmpty()) {
                @Suppress("DEPRECATION")
                manager.notifyAppWidgetViewDataChanged(ids, R.id.widget_master_list)
            }
        }

        private fun switchPage(context: Context, delta: Int) {
            val cache = AppPrefs.getMasterWidgetCache(context)
            val items = AppPrefs.parseMasterWidgetItems(cache)
            if (items.size <= 1) return
            val next = (cache.pageIndex + delta).coerceIn(0, items.size - 1)
            setPage(context, next)
        }

        private fun setPage(context: Context, targetIndex: Int) {
            val cache = AppPrefs.getMasterWidgetCache(context)
            val items = AppPrefs.parseMasterWidgetItems(cache)
            if (items.isEmpty()) return
            val clamped = targetIndex.coerceIn(0, items.size - 1)
            AppPrefs.setMasterWidgetPageIndex(context, clamped)
            val manager = AppWidgetManager.getInstance(context)
            val ids = manager.getAppWidgetIds(ComponentName(context, MasterResponseWidgetProvider::class.java))
            if (ids.isNotEmpty()) {
                updateWidgets(context, manager, ids)
                @Suppress("DEPRECATION")
                manager.notifyAppWidgetViewDataChanged(ids, R.id.widget_master_list)
            }
        }

        private suspend fun fetchAndRender(context: Context) {
            val reqSeq = fetchSeq.incrementAndGet()
            fetchMutex.withLock {
                if (reqSeq < fetchSeq.get()) return
                val serverUrl = AppPrefs.getServerUrl(context)
                val json = ServerApiClient.fetchMasterLatest(serverUrl, limit = MAX_DOT_INDICATORS)
                if (reqSeq < fetchSeq.get()) return
                if (json != null && json.optBoolean("ok", false)) {
                    val msgId = if (json.has("messageId") && !json.isNull("messageId")) {
                        json.optString("messageId", "").trim()
                    } else {
                        ""
                    }
                    val summary = json.optString("summary", "").trim()
                    val body = json.optString("body", "").trim()
                    val blocksJson = json.optJSONArray("blocks")?.toString() ?: ""
                    val itemsJson = json.optJSONArray("items")?.toString() ?: ""
                    val timeLabel = json.optString("createdAtLabel", "").trim()
                    val rawCreatedAt = json.optDouble("createdAt", 0.0)
                    val createdAtSec = if (rawCreatedAt.isFinite() && rawCreatedAt > 0.0) rawCreatedAt else 0.0
                    val available = json.optBoolean("available", body.isNotEmpty() || summary.isNotEmpty() || itemsJson.isNotEmpty())
                    if (available) {
                        AppPrefs.setMasterWidgetCache(
                            context = context,
                            messageId = msgId,
                            summary = summary,
                            body = body.ifEmpty { summary },
                            blocksJson = blocksJson,
                            timeLabel = timeLabel,
                            createdAtSec = createdAtSec,
                            itemsJson = itemsJson,
                            resetPage = true,
                            statusText = "",
                        )
                    } else {
                        AppPrefs.setMasterWidgetCache(
                            context = context,
                            messageId = "",
                            summary = "",
                            body = "",
                            blocksJson = "",
                            timeLabel = timeLabel,
                            createdAtSec = 0.0,
                            itemsJson = "",
                            resetPage = true,
                            statusText = "아직 마스터 응답이 없습니다.",
                        )
                    }
                } else {
                    AppPrefs.setMasterWidgetStatus(
                        context = context,
                        statusText = "불러오지 못했습니다. 새로고침(↻) 또는 앱 로그인을 확인해 주세요.",
                    )
                }

                val manager = AppWidgetManager.getInstance(context)
                val ids = manager.getAppWidgetIds(ComponentName(context, MasterResponseWidgetProvider::class.java))
                if (ids.isNotEmpty()) {
                    updateWidgets(context, manager, ids)
                    @Suppress("DEPRECATION")
                    manager.notifyAppWidgetViewDataChanged(ids, R.id.widget_master_list)
                }
            }
        }

        private fun updateWidgets(
            context: Context,
            appWidgetManager: AppWidgetManager,
            appWidgetIds: IntArray,
        ) {
            val cache = AppPrefs.getMasterWidgetCache(context)
            appWidgetIds.forEach { widgetId ->
                val options = appWidgetManager.getAppWidgetOptions(widgetId)
                val minHeightDp = options?.getInt(AppWidgetManager.OPTION_APPWIDGET_MIN_HEIGHT, 180) ?: 180
                val isCompact = minHeightDp < COMPACT_HEIGHT_THRESHOLD_DP

                val views = buildRemoteViews(context, widgetId, cache, isCompact)
                appWidgetManager.updateAppWidget(widgetId, views)
            }
        }

        private fun buildRemoteViews(
            context: Context,
            widgetId: Int,
            cache: AppPrefs.MasterWidgetCache,
            isCompact: Boolean,
        ): RemoteViews {
            val views = RemoteViews(context.packageName, R.layout.widget_master_response)

            val openMasterIntent = WidgetIntents.createLaunchPendingIntent(
                context = context,
                requestCode = REQ_OPEN_MASTER,
                roomId = WidgetIntents.MASTER_ROOM_ID,
            )
            val voiceIntent = WidgetIntents.createLaunchPendingIntent(
                context = context,
                requestCode = REQ_VOICE,
                roomId = WidgetIntents.MASTER_ROOM_ID,
                voiceShortcut = true,
            )
            val refreshIntent = Intent(context, MasterResponseWidgetProvider::class.java).apply {
                action = ACTION_REFRESH
            }
            val refreshPendingIntent = PendingIntent.getBroadcast(
                context,
                REQ_REFRESH,
                refreshIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )

            views.setOnClickPendingIntent(R.id.widget_master_title, openMasterIntent)
            views.setOnClickPendingIntent(R.id.widget_master_open, openMasterIntent)
            views.setOnClickPendingIntent(R.id.widget_master_empty, openMasterIntent)
            views.setOnClickPendingIntent(R.id.widget_master_voice, voiceIntent)
            views.setOnClickPendingIntent(R.id.widget_master_refresh, refreshPendingIntent)

            val items = AppPrefs.parseMasterWidgetItems(cache)
            val pageCount = items.size
            val pageIndex = if (pageCount > 0) cache.pageIndex.coerceIn(0, pageCount - 1) else 0
            val activeItem = items.getOrNull(pageIndex)
            val activeTimeLabel = activeItem?.timeLabel?.ifBlank { cache.timeLabel } ?: cache.timeLabel
            val activeCreatedAtSec = activeItem?.createdAtSec?.takeIf { it > 0.0 } ?: cache.createdAtSec
            val activeQuestion = activeItem?.question?.trim().orEmpty()

            if (activeQuestion.isNotBlank()) {
                views.setTextViewText(R.id.widget_master_question, "Q. $activeQuestion")
                views.setViewVisibility(R.id.widget_master_question, View.VISIBLE)
            } else {
                views.setViewVisibility(R.id.widget_master_question, View.GONE)
            }

            val formattedTimeBadge = formatTimeBadgeText(activeTimeLabel, activeCreatedAtSec)
            if (formattedTimeBadge.isNotBlank()) {
                views.setTextViewText(R.id.widget_master_time, formattedTimeBadge)
                views.setViewVisibility(R.id.widget_master_time, View.VISIBLE)
            } else {
                views.setViewVisibility(R.id.widget_master_time, View.GONE)
            }

            if (pageCount > 1) {
                views.setViewVisibility(R.id.widget_master_pager, View.VISIBLE)
                views.setTextViewText(R.id.widget_master_page_label, "${pageIndex + 1}/$pageCount")

                val prevIntent = PendingIntent.getBroadcast(
                    context,
                    REQ_PREV_PAGE,
                    Intent(context, MasterResponseWidgetProvider::class.java).apply { action = ACTION_PREV_PAGE },
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                )
                val nextIntent = PendingIntent.getBroadcast(
                    context,
                    REQ_NEXT_PAGE,
                    Intent(context, MasterResponseWidgetProvider::class.java).apply { action = ACTION_NEXT_PAGE },
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                )
                views.setOnClickPendingIntent(R.id.widget_master_prev, prevIntent)
                views.setOnClickPendingIntent(R.id.widget_master_next, nextIntent)
                views.setInt(R.id.widget_master_prev, "setImageAlpha", if (pageIndex > 0) 255 else 75)
                views.setInt(R.id.widget_master_next, "setImageAlpha", if (pageIndex < pageCount - 1) 255 else 75)

                val dotIds = intArrayOf(
                    R.id.widget_dot_0,
                    R.id.widget_dot_1,
                    R.id.widget_dot_2,
                    R.id.widget_dot_3,
                    R.id.widget_dot_4,
                )
                dotIds.forEachIndexed { idx, dotId ->
                    if (idx < pageCount) {
                        views.setViewVisibility(dotId, View.VISIBLE)
                        views.setImageViewResource(
                            dotId,
                            if (idx == pageIndex) R.drawable.widget_dot_active else R.drawable.widget_dot_inactive,
                        )
                        val jumpIntent = PendingIntent.getBroadcast(
                            context,
                            REQ_JUMP_PAGE_BASE + idx,
                            Intent(context, MasterResponseWidgetProvider::class.java).apply {
                                action = ACTION_JUMP_PAGE
                                putExtra(EXTRA_PAGE_INDEX, idx)
                            },
                            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                        )
                        views.setOnClickPendingIntent(dotId, jumpIntent)
                    } else {
                        views.setViewVisibility(dotId, View.GONE)
                    }
                }
            } else {
                views.setViewVisibility(R.id.widget_master_pager, View.GONE)
            }

            if (cache.statusText.isNotBlank()) {
                views.setTextViewText(R.id.widget_master_empty, cache.statusText)
            } else {
                views.setTextViewText(
                    R.id.widget_master_empty,
                    context.getString(R.string.widget_master_empty),
                )
            }

            views.setViewVisibility(
                R.id.widget_master_footer,
                if (isCompact) View.GONE else View.VISIBLE,
            )

            val serviceIntent = Intent(context, MasterResponseWidgetService::class.java).apply {
                putExtra(AppWidgetManager.EXTRA_APPWIDGET_ID, widgetId)
                data = Uri.parse(toUri(Intent.URI_INTENT_SCHEME))
            }
            @Suppress("DEPRECATION")
            views.setRemoteAdapter(R.id.widget_master_list, serviceIntent)
            views.setEmptyView(R.id.widget_master_list, R.id.widget_master_empty)

            // API 31+에서 fillInIntent extras가 병합되려면 템플릿은 FLAG_MUTABLE이어야 함
            val listTemplateIntent = Intent(context, MasterResponseWidgetProvider::class.java).apply {
                action = ACTION_ITEM_CLICK
            }
            val mutabilityFlag = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                PendingIntent.FLAG_MUTABLE
            } else {
                0
            }
            val listTemplatePendingIntent = PendingIntent.getBroadcast(
                context,
                REQ_LIST_TEMPLATE,
                listTemplateIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or mutabilityFlag,
            )
            views.setPendingIntentTemplate(R.id.widget_master_list, listTemplatePendingIntent)

            return views
        }

        internal fun formatRelativeTime(createdAtSec: Double, nowMs: Long = System.currentTimeMillis()): String {
            if (!createdAtSec.isFinite() || createdAtSec <= 0.0) return ""
            val diffSec = ((nowMs / 1000L) - createdAtSec.toLong()).coerceAtLeast(0L)
            return when {
                diffSec < 60L -> "방금 전"
                diffSec < 3600L -> "${diffSec / 60L}분 전"
                diffSec < 86400L -> "${diffSec / 3600L}시간 전"
                diffSec < 86400L * 30L -> "${diffSec / 86400L}일 전"
                diffSec < 86400L * 365L -> "${diffSec / (86400L * 30L)}개월 전"
                else -> "${diffSec / (86400L * 365L)}년 전"
            }
        }

        internal fun formatTimeBadgeText(timeLabel: String, createdAtSec: Double, nowMs: Long = System.currentTimeMillis()): String {
            val cleanLabel = timeLabel.trim()
            val rel = formatRelativeTime(createdAtSec, nowMs)
            return when {
                cleanLabel.isNotEmpty() && rel.isNotEmpty() -> "$cleanLabel · $rel"
                cleanLabel.isNotEmpty() -> cleanLabel
                else -> rel
            }
        }
    }
}
