package app.oshyun.secondbrain

import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.Context
import android.widget.RemoteViews

/**
 * 4x2 크기 조절형 빠른 실행 대시보드 위젯.
 * 음성 질문, 마스터, 세컨브레인, 봇개발, 앱 열기 원터치 진입을 제공한다.
 */
class SecondBotWidgetProvider : AppWidgetProvider() {

    override fun onUpdate(
        context: Context,
        appWidgetManager: AppWidgetManager,
        appWidgetIds: IntArray,
    ) {
        val views = buildRemoteViews(context)
        appWidgetIds.forEach { widgetId ->
            appWidgetManager.updateAppWidget(widgetId, views)
        }
    }

    companion object {
        private const val REQ_OPEN_APP = 1001
        private const val REQ_VOICE = 1002
        private const val REQ_MASTER = 1003
        private const val REQ_VAULT = 1004
        private const val REQ_CODING = 1005

        private fun buildRemoteViews(context: Context): RemoteViews {
            val views = RemoteViews(context.packageName, R.layout.widget_second_bot)
            val openAppIntent = WidgetIntents.createLaunchPendingIntent(context, REQ_OPEN_APP)

            views.setOnClickPendingIntent(R.id.widget_header, openAppIntent)
            views.setOnClickPendingIntent(R.id.widget_btn_open, openAppIntent)
            views.setOnClickPendingIntent(
                R.id.widget_btn_voice,
                WidgetIntents.createLaunchPendingIntent(context, REQ_VOICE, voiceShortcut = true),
            )
            views.setOnClickPendingIntent(
                R.id.widget_btn_master,
                WidgetIntents.createLaunchPendingIntent(context, REQ_MASTER, roomId = "__core__"),
            )
            views.setOnClickPendingIntent(
                R.id.widget_btn_vault,
                WidgetIntents.createLaunchPendingIntent(context, REQ_VAULT, roomId = "__expert_vault__"),
            )
            views.setOnClickPendingIntent(
                R.id.widget_btn_coding,
                WidgetIntents.createLaunchPendingIntent(context, REQ_CODING, roomId = "__expert_coding__"),
            )
            return views
        }
    }
}
