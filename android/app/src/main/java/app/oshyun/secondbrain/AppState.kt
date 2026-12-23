package app.oshyun.secondbrain

import java.util.concurrent.ConcurrentHashMap

data class RunningRoomInfo(
    val roomId: String,
    val title: String,
    val statusText: String,
    val startedAtMs: Long,
)

/** 현재 앱 포그라운드 여부, 활성 대화방 및 응답 생성 중인 대화방 상태를 보관한다. */
object AppState {
    @Volatile
    var isForeground: Boolean = false

    @Volatile
    var activeRoomId: String = ""

    val runningRooms: ConcurrentHashMap<String, RunningRoomInfo> = ConcurrentHashMap()

    fun keyForRoom(roomId: String): String = roomId.ifBlank { "__default__" }
}
