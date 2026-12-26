package app.oshyun.secondbrain

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.widget.Toast
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** 진행 중 알림의 [중단] 버튼 클릭 시 서버에 방 취소 요청을 보내고 알림을 닫는다. */
class CancelActionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val roomId = intent.getStringExtra(NotificationHelper.EXTRA_ROOM_ID).orEmpty().trim()
        val roomKey = AppState.keyForRoom(roomId)
        val previousInfo = synchronized(AppState.progressLock) {
            val prev = AppState.runningRooms.remove(roomKey)
            NotificationHelper.cancelProgressNotification(context, roomKey)
            prev
        }

        val pendingResult = goAsync()
        val appContext = context.applicationContext
        val serverUrl = AppPrefs.getServerUrl(appContext)
        CoroutineScope(Dispatchers.IO).launch {
            try {
                val ok = ServerApiClient.cancelRoom(serverUrl, roomId)
                if (!ok) {
                    if (previousInfo != null) {
                        synchronized(AppState.progressLock) {
                            if (!AppState.runningRooms.containsKey(roomKey)) {
                                AppState.runningRooms[roomKey] = previousInfo
                                if (AppPrefs.getNotificationMode(appContext) != "off") {
                                    NotificationHelper.showProgressNotification(
                                        context = appContext,
                                        roomId = previousInfo.roomId,
                                        title = previousInfo.title,
                                        statusText = previousInfo.statusText,
                                        startedAtMs = previousInfo.startedAtMs,
                                    )
                                }
                            }
                        }
                    }
                    withContext(Dispatchers.Main) {
                        Toast.makeText(
                            appContext,
                            "중단 요청에 실패했습니다. 앱에서 확인해 주세요.",
                            Toast.LENGTH_SHORT
                        ).show()
                    }
                }
            } finally {
                pendingResult.finish()
            }
        }
    }
}
