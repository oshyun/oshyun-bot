package app.oshyun.secondbrain

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

/** 진행 중 알림의 [중단] 버튼 클릭 시 서버에 방 취소 요청을 보내고 알림을 닫는다. */
class CancelActionReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val roomId = intent.getStringExtra(NotificationHelper.EXTRA_ROOM_ID).orEmpty()
        val roomKey = AppState.keyForRoom(roomId)
        AppState.runningRooms.remove(roomKey)
        NotificationHelper.cancelProgressNotification(context, roomId)

        val pendingResult = goAsync()
        val appContext = context.applicationContext
        val serverUrl = AppPrefs.getServerUrl(appContext)
        CoroutineScope(Dispatchers.IO).launch {
            try {
                ServerApiClient.cancelRoom(serverUrl, roomId)
            } finally {
                pendingResult.finish()
            }
        }
    }
}
