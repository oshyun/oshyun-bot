package app.oshyun.secondbrain

import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.Context
import android.widget.RemoteViews

/**
 * 2x1 컴팩트 원터치 음성 질문 위젯.
 */
class SecondBotVoiceWidgetProvider : AppWidgetProvider() {

    override fun onUpdate(
        context: Context,
        appWidgetManager: AppWidgetManager,
        appWidgetIds: IntArray,
    ) {
        val views = RemoteViews(context.packageName, R.layout.widget_voice_quick).apply {
            setOnClickPendingIntent(
                R.id.widget_voice_pill,
                WidgetIntents.createLaunchPendingIntent(
                    context = context,
                    requestCode = REQ_VOICE_PILL,
                    voiceShortcut = true,
                ),
            )
        }
        appWidgetIds.forEach { widgetId ->
            appWidgetManager.updateAppWidget(widgetId, views)
        }
    }

    companion object {
        private const val REQ_VOICE_PILL = 2001
    }
}
