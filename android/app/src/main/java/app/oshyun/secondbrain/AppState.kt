package app.oshyun.secondbrain

import android.content.Context
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicLong

data class RunningRoomInfo(
    val roomId: String,
    val title: String,
    val statusText: String,
    val startedAtMs: Long,
    val turnId: String = "",
    val seq: Long = 0L,
    val updatedAtMs: Long = System.currentTimeMillis(),
)

/** 현재 앱 포그라운드 여부, 활성 대화방 및 응답 생성 중인 대화방 상태를 보관한다. */
object AppState {
    const val DEFAULT_STALE_PROGRESS_MS = 10 * 60 * 1000L

    @Volatile
    var isForeground: Boolean = false

    @Volatile
    var activeRoomId: String = ""

    val progressLock: Any = Any()

    val runningRooms: ConcurrentHashMap<String, RunningRoomInfo> = ConcurrentHashMap()

    private val progressSeqCounter = AtomicLong(0L)
    private val roomNotifGenMap: ConcurrentHashMap<String, AtomicLong> = ConcurrentHashMap()

    fun keyForRoom(roomId: String): String =
        roomId.trim().ifEmpty { WidgetIntents.MASTER_ROOM_ID }

    fun nextProgressSeq(): Long = progressSeqCounter.incrementAndGet()

    fun normalizeStartedAtMs(
        startedAtMs: Long? = null,
        elapsedMs: Long? = null,
        fallbackMs: Long = System.currentTimeMillis(),
    ): Long {
        val now = System.currentTimeMillis()
        if (elapsedMs != null && elapsedMs >= 0L) {
            return (now - elapsedMs).coerceAtMost(now)
        }
        val candidate = if (startedAtMs != null && startedAtMs > 0L) startedAtMs else fallbackMs
        return minOf(candidate, now)
    }

    fun getRoomNotificationGen(roomKey: String): Long =
        roomNotifGenMap[keyForRoom(roomKey)]?.get() ?: 0L

    fun bumpRoomNotificationGen(roomKey: String): Long =
        roomNotifGenMap.computeIfAbsent(keyForRoom(roomKey)) { AtomicLong(0L) }.incrementAndGet()

    fun pruneStaleRunningRooms(context: Context, maxAgeMs: Long = DEFAULT_STALE_PROGRESS_MS) {
        val now = System.currentTimeMillis()
        synchronized(progressLock) {
            val staleKeys = runningRooms.entries
                .filter { now - it.value.updatedAtMs > maxAgeMs }
                .map { it.key }
            for (key in staleKeys) {
                runningRooms.remove(key)
                NotificationHelper.cancelProgressNotification(context, key)
            }
        }
    }
}
