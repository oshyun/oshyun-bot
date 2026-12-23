package app.oshyun.secondbrain

/** 현재 앱 포그라운드 여부 및 사용자가 보고 있는 대화방 ID를 보관한다. */
object AppState {
    @Volatile
    var isForeground: Boolean = false

    @Volatile
    var activeRoomId: String = ""
}
