package app.oshyun.secondbrain

import android.content.Context
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.view.Gravity
import android.view.View
import android.widget.FrameLayout
import android.widget.ImageView
import androidx.core.content.ContextCompat
import androidx.swiperefreshlayout.widget.CircularProgressDrawable
import kotlin.math.min

/**
 * WebView DOM이 동기 판정한 상단(아래로 당김)·하단(위로 당김) 제스처를
 * Android 네이티브 Material 스피너로 렌더링하는 경량 오버레이 뷰.
 *
 * 터치 이벤트를 가로채지 않으므로 WebView 내부 스크롤(사이드바·패널·채팅 본문)과
 * 레이스 컨디션이 발생하지 않는다.
 */
class NativePullRefreshView(context: Context) : FrameLayout(context) {

    private val density = context.resources.displayMetrics.density
    private val accentColor = ContextCompat.getColor(context, R.color.brand_accent)
    private val borderDefaultColor = Color.parseColor("#E2E8F0")

    private val circleSizePx = dp(40)
    private val topAnchorMarginPx = dp(64)
    private val maxPullTravelPx = dp(74)
    private val hiddenOffsetPx = dp(56)
    private val restingOffsetPx = dp(18)

    private val circleBg = GradientDrawable().apply {
        shape = GradientDrawable.OVAL
        setColor(Color.WHITE)
        setStroke(dp(1), borderDefaultColor)
    }

    private val progressDrawable = CircularProgressDrawable(context).apply {
        setColorSchemeColors(accentColor)
        strokeWidth = 2.6f * density
        centerRadius = 8.5f * density
        setArrowDimensions(8f * density, 5f * density)
        arrowEnabled = true
    }

    private val spinnerContainer: FrameLayout
    private val spinnerImage: ImageView

    private var currentDirection: String = DIRECTION_TOP
    private var isRefreshingState = false
    private var currentBottomMarginPx = dp(84)
    private var animGen: Int = 0

    init {
        isClickable = false
        isFocusable = false
        clipChildren = false
        clipToPadding = false
        visibility = View.GONE

        spinnerImage = ImageView(context).apply {
            setImageDrawable(progressDrawable)
            scaleType = ImageView.ScaleType.CENTER
        }

        spinnerContainer = FrameLayout(context).apply {
            background = circleBg
            elevation = 4f * density
            addView(
                spinnerImage,
                LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT, Gravity.CENTER)
            )
        }

        addView(
            spinnerContainer,
            LayoutParams(circleSizePx, circleSizePx, Gravity.TOP or Gravity.CENTER_HORIZONTAL).apply {
                topMargin = topAnchorMarginPx
            }
        )
    }

    fun updatePull(direction: String, progress: Float, ready: Boolean, bottomOffsetDp: Float) {
        if (isRefreshingState) return
        val clampedProgress = progress.coerceIn(0f, 1.5f)
        val normalizedDir = if (direction == DIRECTION_BOTTOM) DIRECTION_BOTTOM else DIRECTION_TOP

        applyAnchorLayout(normalizedDir, bottomOffsetDp)
        animGen += 1
        spinnerContainer.animate().cancel()

        if (visibility != View.VISIBLE) {
            visibility = View.VISIBLE
        }

        val travelRatio = min(1f, clampedProgress)
        val travel = travelRatio * maxPullTravelPx
        val txY = if (normalizedDir == DIRECTION_BOTTOM) {
            hiddenOffsetPx - travel
        } else {
            travel - hiddenOffsetPx
        }

        spinnerContainer.translationY = txY
        spinnerContainer.alpha = min(1f, clampedProgress * 1.45f)
        val scale = if (ready) 1.06f else (0.86f + 0.14f * travelRatio)
        spinnerContainer.scaleX = scale
        spinnerContainer.scaleY = scale

        circleBg.setStroke(dp(1), if (ready) accentColor else borderDefaultColor)

        if (progressDrawable.isRunning) {
            progressDrawable.stop()
        }
        progressDrawable.arrowEnabled = true
        progressDrawable.setStartEndTrim(0f, min(0.8f, clampedProgress * 0.78f))
        progressDrawable.setProgressRotation(clampedProgress * 0.65f)
        progressDrawable.arrowScale = min(1f, clampedProgress * 1.15f)
    }

    fun startRefreshing(direction: String, bottomOffsetDp: Float) {
        val normalizedDir = if (direction == DIRECTION_BOTTOM) DIRECTION_BOTTOM else DIRECTION_TOP
        applyAnchorLayout(normalizedDir, bottomOffsetDp)
        isRefreshingState = true
        visibility = View.VISIBLE
        animGen += 1
        spinnerContainer.animate().cancel()

        circleBg.setStroke(dp(1), accentColor)
        progressDrawable.arrowEnabled = false
        if (!progressDrawable.isRunning) {
            progressDrawable.start()
        }

        val targetY = if (normalizedDir == DIRECTION_BOTTOM) -restingOffsetPx.toFloat() else restingOffsetPx.toFloat()
        spinnerContainer.animate()
            .translationY(targetY)
            .alpha(1f)
            .scaleX(1f)
            .scaleY(1f)
            .setDuration(160L)
            .start()
    }

    fun cancelPull() {
        if (isRefreshingState) return
        if (visibility != View.VISIBLE) return
        val gen = ++animGen
        spinnerContainer.animate().cancel()
        val exitY = if (currentDirection == DIRECTION_BOTTOM) hiddenOffsetPx.toFloat() else -hiddenOffsetPx.toFloat()
        spinnerContainer.animate()
            .translationY(exitY)
            .alpha(0f)
            .scaleX(0.82f)
            .scaleY(0.82f)
            .setDuration(170L)
            .withEndAction {
                if (gen == animGen && !isRefreshingState) {
                    progressDrawable.stop()
                    visibility = View.GONE
                }
            }
            .start()
    }

    fun stopRefreshing() {
        isRefreshingState = false
        val gen = ++animGen
        spinnerContainer.animate().cancel()
        if (visibility != View.VISIBLE) {
            progressDrawable.stop()
            return
        }
        spinnerContainer.animate()
            .alpha(0f)
            .scaleX(0.75f)
            .scaleY(0.75f)
            .setDuration(180L)
            .withEndAction {
                if (gen == animGen && !isRefreshingState) {
                    progressDrawable.stop()
                    visibility = View.GONE
                }
            }
            .start()
    }

    private fun applyAnchorLayout(direction: String, bottomOffsetDp: Float) {
        val nextBottomMargin = dp(bottomOffsetDp.coerceIn(16f, 220f))
        if (currentDirection == direction && (direction != DIRECTION_BOTTOM || currentBottomMarginPx == nextBottomMargin)) {
            return
        }
        currentDirection = direction
        currentBottomMarginPx = nextBottomMargin
        val lp = (spinnerContainer.layoutParams as? LayoutParams)
            ?: LayoutParams(circleSizePx, circleSizePx)
        if (direction == DIRECTION_BOTTOM) {
            lp.gravity = Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL
            lp.topMargin = 0
            lp.bottomMargin = nextBottomMargin
        } else {
            lp.gravity = Gravity.TOP or Gravity.CENTER_HORIZONTAL
            lp.topMargin = topAnchorMarginPx
            lp.bottomMargin = 0
        }
        spinnerContainer.layoutParams = lp
    }

    private fun dp(value: Int): Int = (value * density).toInt()
    private fun dp(value: Float): Int = (value * density).toInt()

    companion object {
        const val DIRECTION_TOP = "top"
        const val DIRECTION_BOTTOM = "bottom"
    }
}
