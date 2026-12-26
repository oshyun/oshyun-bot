package app.oshyun.secondbrain

import android.content.Context
import android.content.Intent
import android.widget.RemoteViews
import android.widget.RemoteViewsService

/**
 * 최근 마스터 응답 위젯의 스크롤 가능한 본문 ListView를 공급하는 RemoteViewsService.
 */
class MasterResponseWidgetService : RemoteViewsService() {
    override fun onGetViewFactory(intent: Intent): RemoteViewsFactory =
        MasterResponseViewsFactory(applicationContext)
}

private class MasterResponseViewsFactory(
    private val context: Context,
) : RemoteViewsService.RemoteViewsFactory {

    private var paragraphs: List<String> = emptyList()

    override fun onCreate() {
        loadFromCache()
    }

    override fun onDataSetChanged() {
        loadFromCache()
    }

    override fun onDestroy() {
        paragraphs = emptyList()
    }

    override fun getCount(): Int = paragraphs.size

    override fun getViewAt(position: Int): RemoteViews {
        val text = paragraphs.getOrNull(position).orEmpty()
        return RemoteViews(context.packageName, R.layout.widget_master_response_item).apply {
            setTextViewText(R.id.widget_master_item_text, text)
            val fillIntent = Intent().apply {
                putExtra(NotificationHelper.EXTRA_ROOM_ID, WidgetIntents.MASTER_ROOM_ID)
            }
            setOnClickFillInIntent(R.id.widget_master_item_root, fillIntent)
        }
    }

    override fun getLoadingView(): RemoteViews? = null

    override fun getViewTypeCount(): Int = 1

    override fun getItemId(position: Int): Long = position.toLong()

    override fun hasStableIds(): Boolean = false

    private fun loadFromCache() {
        val cache = AppPrefs.getMasterWidgetCache(context)
        val source = cache.body.ifBlank { cache.summary }.trim()
        paragraphs = if (source.isEmpty()) {
            emptyList()
        } else {
            source
                .replace("\r\n", "\n")
                .split("\n")
                .map { it.trimEnd() }
                .filter { it.isNotBlank() }
        }
    }
}
