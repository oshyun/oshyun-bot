package app.oshyun.secondbrain

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.view.View
import android.widget.RemoteViews
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/**
 * 자유 리사이즈(소형~대형) 가능한 '최근 마스터 응답' 홈 화면 위젯.
 * - 큰 크기에서 RemoteViewsService(ListView)로 본문 전체 스크롤 지원
 * - 작은 크기에서는 하단 액션 바를 숨겨 본문 공간 확보
 * - 헤더 새로고침(↻) 버튼 및 탭 시 마스터(__core__) 방 이동 지원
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
        if (intent.action == ACTION_REFRESH) {
            val pendingResult = goAsync()
            widgetScope.launch {
                try {
                    fetchAndRender(context.applicationContext)
                } finally {
                    pendingResult.finish()
                }
            }
        }
    }

    companion object {
        const val ACTION_REFRESH = "app.oshyun.secondbrain.ACTION_REFRESH_MASTER_WIDGET"
        private const val REQ_OPEN_MASTER = 3001
        private const val REQ_VOICE = 3002
        private const val REQ_REFRESH = 3003
        private const val REQ_LIST_TEMPLATE = 3004
        private const val COMPACT_HEIGHT_THRESHOLD_DP = 140

        private val widgetScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

        fun refreshAllAsync(context: Context) {
            val appCtx = context.applicationContext
            val manager = AppWidgetManager.getInstance(appCtx)
            val ids = manager.getAppWidgetIds(ComponentName(appCtx, MasterResponseWidgetProvider::class.java))
            if (ids.isEmpty()) return
            widgetScope.launch {
                fetchAndRender(appCtx)
            }
        }

        private suspend fun fetchAndRender(context: Context) {
            val serverUrl = AppPrefs.getServerUrl(context)
            val json = ServerApiClient.fetchMasterLatest(serverUrl)
            if (json != null && json.optBoolean("ok", false)) {
                val summary = json.optString("summary", "").trim()
                val body = json.optString("body", "").trim()
                val timeLabel = json.optString("createdAtLabel", "").trim()
                val available = json.optBoolean("available", body.isNotEmpty() || summary.isNotEmpty())
                if (available) {
                    AppPrefs.setMasterWidgetCache(
                        context = context,
                        summary = summary,
                        body = body.ifEmpty { summary },
                        timeLabel = timeLabel,
                        statusText = "",
                    )
                } else {
                    AppPrefs.setMasterWidgetCache(
                        context = context,
                        summary = "",
                        body = "",
                        timeLabel = timeLabel,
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
                manager.notifyAppWidgetViewDataChanged(ids, R.id.widget_master_list)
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

            if (cache.timeLabel.isNotBlank()) {
                views.setTextViewText(R.id.widget_master_time, cache.timeLabel)
                views.setViewVisibility(R.id.widget_master_time, View.VISIBLE)
            } else {
                views.setViewVisibility(R.id.widget_master_time, View.GONE)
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

            val listClickTemplate = Intent(context, MainActivity::class.java).apply {
                action = Intent.ACTION_VIEW
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or
                    Intent.FLAG_ACTIVITY_CLEAR_TOP or
                    Intent.FLAG_ACTIVITY_SINGLE_TOP
            }
            val listTemplatePendingIntent = PendingIntent.getActivity(
                context,
                REQ_LIST_TEMPLATE,
                listClickTemplate,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
            views.setPendingIntentTemplate(R.id.widget_master_list, listTemplatePendingIntent)

            return views
        }
    }
}
