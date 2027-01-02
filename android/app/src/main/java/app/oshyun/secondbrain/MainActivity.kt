package app.oshyun.secondbrain

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.app.DownloadManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.Typeface
import android.net.ConnectivityManager
import android.net.Network
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.SystemClock
import android.provider.MediaStore
import android.provider.OpenableColumns
import android.speech.RecognizerIntent
import android.util.TypedValue
import android.view.Gravity
import android.view.HapticFeedbackConstants
import android.view.View
import android.view.ViewGroup
import android.view.WindowManager
import android.view.inputmethod.InputMethodManager
import android.webkit.CookieManager
import android.webkit.MimeTypeMap
import android.webkit.PermissionRequest
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.lifecycleScope
import com.google.firebase.FirebaseApp
import com.google.firebase.messaging.FirebaseMessaging
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File

class MainActivity : AppCompatActivity() {

    private lateinit var rootContainer: FrameLayout
    private lateinit var webView: RichContentWebView
    private lateinit var pullRefreshView: NativePullRefreshView
    private lateinit var splashOverlay: View
    private lateinit var offlineOverlay: View
    private var offlineRetryButton: Button? = null

    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var cameraPhotoUri: Uri? = null
    private var cameraPhotoFile: File? = null
    private var pendingPermissionRequest: PermissionRequest? = null

    private var pageLoadedOnce = false
    private var checkedUpdateOnLaunch = false
    private var hasMainFrameError = false
    private var wasNetworkLost = false
    private var lastAutoReloadMs = 0L
    private var lastImeVisible: Boolean? = null
    private var lastBackPressedMs = 0L
    private val resetRefreshSpinnerRunnable = Runnable {
        if (::pullRefreshView.isInitialized) {
            pullRefreshView.stopRefreshing()
        }
    }

    private var pendingSharedPayload: SharedPayload? = null
    private var pendingVoiceShortcut = false

    private var networkCallbackRegistered = false
    private val connectivityManager by lazy {
        getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
    }
    private val networkCallback = object : ConnectivityManager.NetworkCallback() {
        override fun onLost(network: Network) {
            wasNetworkLost = true
        }

        override fun onAvailable(network: Network) {
            runOnUiThread {
                val now = SystemClock.elapsedRealtime()
                if (hasMainFrameError && wasNetworkLost && now - lastAutoReloadMs >= 5000L && !isFinishing && !isDestroyed) {
                    wasNetworkLost = false
                    lastAutoReloadMs = now
                    triggerOfflineRetry()
                }
            }
        }
    }

    private val notificationPermissionLauncher =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { _ ->
            webView.evaluateJavascript(
                "window.OshyunNativeBridge && window.OshyunNativeBridge.syncFcmStatus && window.OshyunNativeBridge.syncFcmStatus();",
                null
            )
        }

    private val audioPermissionLauncher =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            val req = pendingPermissionRequest
            pendingPermissionRequest = null
            if (granted) {
                req?.grant(req.resources)
            } else {
                req?.deny()
            }
        }

    private val fileChooserLauncher =
        registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
            val callback = filePathCallback ?: return@registerForActivityResult
            filePathCallback = null
            val capturedFile = cameraPhotoFile
            val capturedUri = cameraPhotoUri
            cameraPhotoFile = null
            cameraPhotoUri = null

            if (result.resultCode != Activity.RESULT_OK) {
                runCatching { capturedFile?.delete() }
                callback.onReceiveValue(null)
                return@registerForActivityResult
            }

            val rawUris = extractFileChooserUris(result.resultCode, result.data, capturedFile, capturedUri)
            if (rawUris.isNullOrEmpty()) {
                callback.onReceiveValue(null)
                return@registerForActivityResult
            }

            // 외부 content:// URI 임시 권한 만료·WebView FD 재오픈 실패 방지를 위해 앱 cacheDir로 선복사
            lifecycleScope.launch {
                val cachedUris = withContext(Dispatchers.IO) {
                    copyFileChooserUrisToCache(rawUris, capturedUri)
                }
                if (isDestroyed || isFinishing) {
                    callback.onReceiveValue(null)
                } else {
                    callback.onReceiveValue(cachedUris)
                }
            }
        }

    private val speechLauncher =
        registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
            if (result.resultCode != Activity.RESULT_OK) return@registerForActivityResult
            val spoken = result.data
                ?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)
                ?.firstOrNull()
                ?.trim()
                .orEmpty()
            if (spoken.isNotEmpty() && pageLoadedOnce) {
                val quoted = JSONObject.quote(spoken)
                webView.evaluateJavascript(
                    "window.OshyunNativeBridge && window.OshyunNativeBridge.onNativeSpeechResult && window.OshyunNativeBridge.onNativeSpeechResult($quoted);",
                    null
                )
            }
        }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        // Android 15 Edge-to-Edge 라이트 테마 설정
        WindowCompat.setDecorFitsSystemWindows(window, false)
        WindowInsetsControllerCompat(window, window.decorView).apply {
            isAppearanceLightStatusBars = true
            isAppearanceLightNavigationBars = true
        }

        NotificationChannels.ensureAll(this)
        requestNotificationPermissionIfNeeded()

        rootContainer = FrameLayout(this).apply {
            setBackgroundColor(Color.WHITE)
            isFocusable = true
            isFocusableInTouchMode = true
        }
        webView = RichContentWebView(this).apply {
            overScrollMode = View.OVER_SCROLL_NEVER
            isLongClickable = true
            isHapticFeedbackEnabled = true
            onImageStreamsReceived = { openedStreams ->
                handleOpenedImageStreams(openedStreams)
            }
        }
        pullRefreshView = NativePullRefreshView(this)
        splashOverlay = buildSplashOverlay()
        offlineOverlay = buildOfflineOverlay()

        rootContainer.addView(
            webView,
            FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
        )
        rootContainer.addView(
            pullRefreshView,
            FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
        )
        rootContainer.addView(
            offlineOverlay,
            FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
        )
        rootContainer.addView(
            splashOverlay,
            FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
        )
        setContentView(rootContainer)
        suppressSoftKeyboard()

        // 시스템 바·노치(컷아웃)·키보드(IME) 인셋 자동 반영
        ViewCompat.setOnApplyWindowInsetsListener(rootContainer) { view, insets ->
            val sysBars = insets.getInsets(
                WindowInsetsCompat.Type.systemBars() or
                    WindowInsetsCompat.Type.displayCutout() or
                    WindowInsetsCompat.Type.ime()
            )
            view.setPadding(sysBars.left, sysBars.top, sysBars.right, sysBars.bottom)

            val imeVisible = insets.isVisible(WindowInsetsCompat.Type.ime())
            if (lastImeVisible != imeVisible) {
                lastImeVisible = imeVisible
                if (pageLoadedOnce) {
                    webView.evaluateJavascript(
                        "window.OshyunNativeBridge && window.OshyunNativeBridge.onImeChanged && window.OshyunNativeBridge.onImeChanged($imeVisible);",
                        null
                    )
                }
            }
            // 소비한 systemBars/displayCutout/ime 인셋이 하위 WebView env(safe-area-inset-*)로 중복 전달되지 않도록 차단
            WindowInsetsCompat.CONSUMED
        }

        val cookieManager = CookieManager.getInstance()
        cookieManager.setAcceptCookie(true)
        cookieManager.setAcceptThirdPartyCookies(webView, true)

        with(webView.settings) {
            javaScriptEnabled = true
            domStorageEnabled = true
            mediaPlaybackRequiresUserGesture = false
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            userAgentString = "$userAgentString OshyunAndroidApp/1.0"
        }

        val bridge = AndroidJsBridge(
            context = applicationContext,
            onRequestNotificationPermission = { runOnUiThread { requestNotificationPermissionIfNeeded(force = true) } },
            onSyncFcmToken = { syncFcmTokenWithServer() },
            onCheckForAppUpdate = { runOnUiThread { AppUpdater.checkForUpdate(this, silent = false) } },
            onPerformHaptic = { style -> runOnUiThread { performNativeHaptic(style) } },
            onShareText = { title, text -> runOnUiThread { launchShareSheet(title, text) } },
            onStartNativeSpeechInput = { runOnUiThread { launchNativeSpeechInput() } },
            onSetKeepScreenOn = { enabled -> runOnUiThread { updateKeepScreenOn(enabled) } },
            onPasteClipboardImage = { runOnUiThread { pasteClipboardImagesAsync() } },
            onSetPullToRefreshEnabled = { _ -> },
            onUpdatePullToRefresh = { direction, progress, ready, bottomOffsetDp ->
                runOnUiThread {
                    if (canNativeSwipeRefresh()) {
                        pullRefreshView.updatePull(direction, progress, ready, bottomOffsetDp)
                    } else {
                        pullRefreshView.cancelPull()
                    }
                }
            },
            onFinishPullToRefresh = { direction, shouldTrigger, bottomOffsetDp ->
                runOnUiThread {
                    if (shouldTrigger && canNativeSwipeRefresh()) {
                        handleNativeSwipeRefresh(direction, bottomOffsetDp)
                    } else {
                        pullRefreshView.cancelPull()
                    }
                }
            },
            onCancelPullToRefresh = {
                runOnUiThread {
                    pullRefreshView.cancelPull()
                }
            },
        )
        webView.addJavascriptInterface(bridge, "OshyunAndroid")

        webView.setDownloadListener { url, userAgent, contentDisposition, mimeType, _ ->
            val fileName = URLUtil.guessFileName(url, contentDisposition, mimeType)
            val uri = runCatching { Uri.parse(url) }.getOrNull()
            val serverHost = Uri.parse(AppPrefs.getServerUrl(this)).host
            val sameHost = !serverHost.isNullOrBlank() && uri?.host.equals(serverHost, ignoreCase = true)
            val isApk = sameHost && (
                mimeType.equals("application/vnd.android.package-archive", ignoreCase = true) ||
                (uri != null && isApkDownloadUri(uri, serverHost)) ||
                fileName.endsWith(".apk", ignoreCase = true)
            )
            if (isApk) {
                AppUpdater.installFromUrl(this, url, fileName)
            } else {
                enqueueNativeDownload(url, userAgent, contentDisposition, mimeType)
            }
        }

        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                val uri = request?.url ?: return false
                val serverHost = Uri.parse(AppPrefs.getServerUrl(this@MainActivity)).host
                if (isApkDownloadUri(uri, serverHost)) {
                    AppUpdater.installFromUrl(this@MainActivity, uri.toString())
                    return true
                }
                if (uri.host == serverHost) {
                    return false
                }
                return runCatching {
                    startActivity(Intent(Intent.ACTION_VIEW, uri))
                    true
                }.getOrDefault(false)
            }

            override fun onPageStarted(view: WebView?, url: String?, favicon: Bitmap?) {
                super.onPageStarted(view, url, favicon)
                if (url?.startsWith("chrome-error://") != true) {
                    hasMainFrameError = false
                }
            }

            override fun onPageCommitVisible(view: WebView?, url: String?) {
                super.onPageCommitVisible(view, url)
                if (!hasMainFrameError && url?.startsWith("chrome-error://") != true) {
                    hideSplashOverlay()
                }
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                super.onPageFinished(view, url)
                val isErrorPage = url?.startsWith("chrome-error://") == true
                val loadedPath = url?.let { runCatching { Uri.parse(it).path }.getOrNull() }.orEmpty()
                val isLoginPage = loadedPath.startsWith("/login")
                val isReady = !hasMainFrameError && !isErrorPage && !isLoginPage
                pageLoadedOnce = isReady
                stopNativeRefreshSpinner()
                CookieManager.getInstance().flush()
                if (!hasMainFrameError && !isErrorPage) {
                    hideSplashOverlay()
                    offlineOverlay.visibility = View.GONE
                    resetOfflineRetryButton()
                } else {
                    resetOfflineRetryButton()
                }
                if (!isReady) {
                    AppState.activeRoomId = ""
                } else {
                    AppState.pruneStaleRunningRooms(applicationContext)
                    syncFcmTokenWithServer()
                    if (!checkedUpdateOnLaunch) {
                        checkedUpdateOnLaunch = true
                        AppUpdater.checkForUpdate(this@MainActivity, silent = true)
                    }
                    webView.evaluateJavascript(
                        "window.OshyunNativeBridge && window.OshyunNativeBridge.syncRunningRooms && window.OshyunNativeBridge.syncRunningRooms();",
                        null
                    )
                    if (!pendingVoiceShortcut) {
                        suppressSoftKeyboard()
                        webView.evaluateJavascript(
                            "window.OshyunNativeBridge && window.OshyunNativeBridge.blurChatInput && window.OshyunNativeBridge.blurChatInput();",
                            null
                        )
                    }
                    deliverPendingActions()
                }
            }

            override fun onReceivedError(
                view: WebView?,
                request: WebResourceRequest?,
                error: WebResourceError?
            ) {
                super.onReceivedError(view, request, error)
                if (request?.isForMainFrame == true) {
                    hasMainFrameError = true
                    wasNetworkLost = true
                    pageLoadedOnce = false
                    stopNativeRefreshSpinner()
                    AppState.activeRoomId = ""
                    splashOverlay.visibility = View.GONE
                    resetOfflineRetryButton()
                    offlineOverlay.visibility = View.VISIBLE
                }
            }
        }

        webView.webChromeClient = object : WebChromeClient() {
            override fun onPermissionRequest(request: PermissionRequest?) {
                if (request == null) return
                val serverHost = Uri.parse(AppPrefs.getServerUrl(this@MainActivity)).host
                val reqHost = request.origin?.host
                if (serverHost.isNullOrBlank() || !reqHost.equals(serverHost, ignoreCase = true)) {
                    request.deny()
                    return
                }
                val wantsAudio = request.resources.contains(PermissionRequest.RESOURCE_AUDIO_CAPTURE)
                if (wantsAudio && ContextCompat.checkSelfPermission(
                        this@MainActivity,
                        Manifest.permission.RECORD_AUDIO
                    ) != PackageManager.PERMISSION_GRANTED
                ) {
                    pendingPermissionRequest = request
                    audioPermissionLauncher.launch(Manifest.permission.RECORD_AUDIO)
                } else {
                    request.grant(request.resources)
                }
            }

            override fun onShowFileChooser(
                webView: WebView?,
                filePathCallback: ValueCallback<Array<Uri>>?,
                fileChooserParams: FileChooserParams?
            ): Boolean {
                this@MainActivity.filePathCallback?.onReceiveValue(null)
                this@MainActivity.filePathCallback = filePathCallback

                val acceptTypes = fileChooserParams?.acceptTypes.orEmpty()
                val wantsCamera = acceptTypes.isEmpty() || acceptTypes.any {
                    it.isBlank() || it == "*/*" || it.startsWith("image/")
                }

                val baseIntent = (fileChooserParams?.createIntent()
                    ?: Intent(Intent.ACTION_GET_CONTENT).apply {
                        addCategory(Intent.CATEGORY_OPENABLE)
                        type = if (wantsCamera) "image/*" else "*/*"
                    }).apply {
                    if (action == Intent.ACTION_GET_CONTENT) {
                        addCategory(Intent.CATEGORY_OPENABLE)
                    }
                    if (type.isNullOrBlank()) {
                        type = if (wantsCamera) "image/*" else "*/*"
                    }
                    if (fileChooserParams?.mode == FileChooserParams.MODE_OPEN_MULTIPLE) {
                        putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                    }
                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                }

                val extraIntents = mutableListOf<Intent>()
                if (wantsCamera) {
                    buildCameraCaptureIntent()?.let { extraIntents.add(it) }
                }

                val chooser = Intent.createChooser(baseIntent, "파일 선택 또는 사진 촬영").apply {
                    if (extraIntents.isNotEmpty()) {
                        putExtra(Intent.EXTRA_INITIAL_INTENTS, extraIntents.toTypedArray())
                    }
                }

                return try {
                    fileChooserLauncher.launch(chooser)
                    true
                } catch (_: Exception) {
                    this@MainActivity.filePathCallback = null
                    false
                }
            }
        }

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (!pageLoadedOnce) {
                    handleFallbackBackPress()
                    return
                }
                webView.evaluateJavascript(
                    "Boolean(window.OshyunNativeBridge && window.OshyunNativeBridge.handleBackPress && window.OshyunNativeBridge.handleBackPress())"
                ) { result ->
                    if (result != "true") {
                        handleFallbackBackPress()
                    }
                }
            }
        })

        registerNetworkCallback()
        captureIncomingActions(intent)

        val initialRoomId = WidgetIntents.extractRoomIdFromIntent(intent)
        val baseUrl = AppPrefs.getServerUrl(this).trimEnd('/')
        val startUrl = if (initialRoomId.isNotEmpty()) {
            NotificationHelper.cancelRoomNotification(this, initialRoomId)
            "$baseUrl/?room=${Uri.encode(initialRoomId)}"
        } else {
            "$baseUrl/"
        }
        webView.loadUrl(startUrl)

        if (intent?.getBooleanExtra(NotificationHelper.EXTRA_ACTION_UPDATE, false) == true) {
            checkedUpdateOnLaunch = true
            AppUpdater.checkForUpdate(this, silent = false)
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)

        if (intent.getBooleanExtra(NotificationHelper.EXTRA_ACTION_UPDATE, false)) {
            AppUpdater.checkForUpdate(this, silent = false)
            return
        }

        captureIncomingActions(intent)
        suppressSoftKeyboard()

        val roomId = WidgetIntents.extractRoomIdFromIntent(intent)
        if (roomId.isNotEmpty()) {
            NotificationHelper.cancelRoomNotification(this, roomId)
            if (AppPrefs.getNotificationMode(this) == "background") {
                NotificationHelper.cancelProgressNotification(this, roomId)
            }
            if (pageLoadedOnce) {
                AppState.activeRoomId = roomId
                val quoted = JSONObject.quote(roomId)
                webView.evaluateJavascript(
                    "window.OshyunNativeBridge && window.OshyunNativeBridge.openRoom($quoted);",
                    null
                )
            } else {
                val baseUrl = AppPrefs.getServerUrl(this).trimEnd('/')
                webView.loadUrl("$baseUrl/?room=${Uri.encode(roomId)}")
            }
        } else if (pageLoadedOnce && !pendingVoiceShortcut) {
            webView.evaluateJavascript(
                "window.OshyunNativeBridge && window.OshyunNativeBridge.blurChatInput && window.OshyunNativeBridge.blurChatInput();",
                null
            )
        }

        if (pageLoadedOnce) {
            deliverPendingActions()
        }
    }

    override fun onResume() {
        super.onResume()
        AppState.isForeground = true
        suppressSoftKeyboard()
        if (pageLoadedOnce && !pendingVoiceShortcut) {
            webView.evaluateJavascript(
                "window.OshyunNativeBridge && window.OshyunNativeBridge.blurChatInput && window.OshyunNativeBridge.blurChatInput();",
                null
            )
        }
        if (AppState.activeRoomId.isNotEmpty()) {
            NotificationHelper.cancelRoomNotification(this, AppState.activeRoomId)
            if (AppPrefs.getNotificationMode(this) == "background") {
                NotificationHelper.cancelProgressNotification(this, AppState.activeRoomId)
            }
        }
        if (pageLoadedOnce && !AppPrefs.isFcmTokenSynced(applicationContext)) {
            syncFcmTokenWithServer()
        }
        AppUpdater.resumePendingInstallIfReady(this)
    }

    override fun onPause() {
        AppState.isForeground = false
        if (AppPrefs.getNotificationMode(this) != "off") {
            synchronized(AppState.progressLock) {
                AppState.runningRooms.values.forEach { info ->
                    NotificationHelper.showProgressNotification(
                        context = applicationContext,
                        roomId = info.roomId,
                        title = info.title,
                        statusText = info.statusText,
                        startedAtMs = info.startedAtMs,
                    )
                }
            }
        }
        CookieManager.getInstance().flush()
        super.onPause()
    }

    override fun onDestroy() {
        AppState.isForeground = false
        AppState.activeRoomId = ""
        unregisterNetworkCallback()
        stopNativeRefreshSpinner()
        pendingPermissionRequest?.deny()
        pendingPermissionRequest = null
        filePathCallback?.onReceiveValue(null)
        filePathCallback = null
        (webView.parent as? ViewGroup)?.removeView(webView)
        webView.destroy()
        super.onDestroy()
    }

    private fun buildSplashOverlay(): View {
        val container = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(Color.WHITE)
        }
        val iconSize = dp(72)
        val icon = ImageView(this).apply {
            setImageResource(R.mipmap.ic_launcher)
            layoutParams = LinearLayout.LayoutParams(iconSize, iconSize).apply {
                bottomMargin = dp(14)
            }
        }
        val title = TextView(this).apply {
            text = getString(R.string.app_name)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 20f)
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(ContextCompat.getColor(this@MainActivity, R.color.brand_text))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply {
                bottomMargin = dp(20)
            }
        }
        val spinner = ProgressBar(this).apply {
            indeterminateTintList = ContextCompat.getColorStateList(this@MainActivity, R.color.brand_accent)
            layoutParams = LinearLayout.LayoutParams(dp(28), dp(28))
        }
        container.addView(icon)
        container.addView(title)
        container.addView(spinner)
        return container
    }

    private fun buildOfflineOverlay(): View {
        val container = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setBackgroundColor(Color.WHITE)
            setPadding(dp(28), dp(28), dp(28), dp(28))
            visibility = View.GONE
        }
        val title = TextView(this).apply {
            text = "서버에 연결할 수 없습니다"
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 18f)
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(ContextCompat.getColor(this@MainActivity, R.color.brand_text))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply {
                bottomMargin = dp(8)
            }
        }
        val desc = TextView(this).apply {
            text = "네트워크 연결을 확인해 주세요.\n연결이 복구되면 자동으로 다시 시도합니다."
            gravity = Gravity.CENTER
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
            setTextColor(Color.parseColor("#52525B"))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            ).apply {
                bottomMargin = dp(20)
            }
        }
        val retryBtn = Button(this).apply {
            text = "다시 시도"
            setTextColor(Color.WHITE)
            setBackgroundColor(ContextCompat.getColor(this@MainActivity, R.color.brand_accent))
            setPadding(dp(24), dp(10), dp(24), dp(10))
            setOnClickListener {
                triggerOfflineRetry()
            }
        }
        offlineRetryButton = retryBtn
        container.addView(title)
        container.addView(desc)
        container.addView(retryBtn)
        return container
    }

    private fun canNativeSwipeRefresh(): Boolean {
        return pageLoadedOnce &&
            !hasMainFrameError &&
            offlineOverlay.visibility != View.VISIBLE &&
            splashOverlay.visibility != View.VISIBLE
    }

    private fun handleNativeSwipeRefresh(
        direction: String = NativePullRefreshView.DIRECTION_TOP,
        bottomOffsetDp: Float = 84f,
    ) {
        performNativeHaptic("tick")
        rootContainer.removeCallbacks(resetRefreshSpinnerRunnable)
        if (hasMainFrameError || offlineOverlay.visibility == View.VISIBLE) {
            pullRefreshView.stopRefreshing()
            triggerOfflineRetry()
            return
        }
        pullRefreshView.startRefreshing(direction, bottomOffsetDp)
        if (!pageLoadedOnce) {
            rootContainer.postDelayed(resetRefreshSpinnerRunnable, 5000L)
            webView.reload()
            return
        }
        webView.evaluateJavascript(
            "Boolean(window.OshyunNativeBridge && window.OshyunNativeBridge.onNativeRefresh && window.OshyunNativeBridge.onNativeRefresh())"
        ) { result ->
            if (result == "true") {
                rootContainer.postDelayed(resetRefreshSpinnerRunnable, 450L)
            } else {
                rootContainer.postDelayed(resetRefreshSpinnerRunnable, 8000L)
                webView.reload()
            }
        }
    }

    private fun stopNativeRefreshSpinner() {
        if (!::pullRefreshView.isInitialized) return
        rootContainer.removeCallbacks(resetRefreshSpinnerRunnable)
        pullRefreshView.stopRefreshing()
    }

    private fun triggerOfflineRetry() {
        // 스플래시와 오프라인 화면을 번갈아 깜박이지 않고, 버튼 상태만 바꾼 채 백그라운드 재연결
        hasMainFrameError = false
        offlineRetryButton?.apply {
            isEnabled = false
            text = "연결 확인 중…"
        }
        webView.reload()
    }

    private fun resetOfflineRetryButton() {
        offlineRetryButton?.apply {
            isEnabled = true
            text = "다시 시도"
        }
    }

    private fun hideSplashOverlay() {
        if (splashOverlay.visibility != View.VISIBLE) return
        splashOverlay.animate()
            .alpha(0f)
            .setDuration(220)
            .withEndAction { splashOverlay.visibility = View.GONE }
            .start()
    }

    private fun handleFallbackBackPress() {
        if (webView.canGoBack()) {
            webView.goBack()
            return
        }
        val now = SystemClock.elapsedRealtime()
        if (now - lastBackPressedMs < 2000L) {
            finish()
        } else {
            lastBackPressedMs = now
            Toast.makeText(this, "한 번 더 누르면 앱이 종료됩니다.", Toast.LENGTH_SHORT).show()
        }
    }

    private fun extractFileChooserUris(
        resultCode: Int,
        data: Intent?,
        capturedFile: File?,
        capturedUri: Uri?,
    ): Array<Uri>? {
        val collected = linkedSetOf<Uri>()
        data?.clipData?.let { clip ->
            for (i in 0 until clip.itemCount) {
                clip.getItemAt(i)?.uri?.let { collected.add(it) }
            }
        }
        data?.data?.let { collected.add(it) }
        if (collected.isEmpty()) {
            WebChromeClient.FileChooserParams.parseResult(resultCode, data)
                ?.forEach { uri -> if (uri != null) collected.add(uri) }
        }
        if (collected.isEmpty() && capturedFile != null && capturedFile.exists() && capturedFile.length() > 0L && capturedUri != null) {
            collected.add(capturedUri)
        }
        return if (collected.isNotEmpty()) collected.toTypedArray() else null
    }

    private fun copyFileChooserUrisToCache(
        rawUris: Array<Uri>,
        capturedUri: Uri?,
    ): Array<Uri> {
        val pickedRoot = File(cacheDir, "picked").apply { mkdirs() }
        pruneOldCacheEntries(pickedRoot, maxAgeMs = 24L * 60L * 60L * 1000L)
        pruneOldCacheEntries(File(cacheDir, "camera"), maxAgeMs = 24L * 60L * 60L * 1000L)

        val batchTs = System.currentTimeMillis()
        val resolved = ArrayList<Uri>(rawUris.size)
        rawUris.forEachIndexed { idx, uri ->
            if (capturedUri != null && uri == capturedUri) {
                resolved.add(uri)
                return@forEachIndexed
            }
            val copied = copySingleUriToPickedCache(uri, pickedRoot, batchTs, idx)
            resolved.add(copied ?: uri)
        }
        return resolved.toTypedArray()
    }

    private fun copySingleUriToPickedCache(
        uri: Uri,
        pickedRoot: File,
        batchTs: Long,
        index: Int,
    ): Uri? {
        return try {
            val displayName = resolveSafePickedFileName(uri, batchTs, index)
            val slotDir = File(pickedRoot, "${batchTs}_$index").apply { mkdirs() }
            val destFile = File(slotDir, displayName)
            contentResolver.openInputStream(uri)?.use { input ->
                destFile.outputStream().use { output ->
                    input.copyTo(output, bufferSize = 32 * 1024)
                }
            } ?: return null
            if (!destFile.exists() || destFile.length() <= 0L) {
                runCatching { destFile.delete() }
                return null
            }
            FileProvider.getUriForFile(
                this,
                "${BuildConfig.APPLICATION_ID}.fileprovider",
                destFile
            )
        } catch (_: Exception) {
            null
        }
    }

    private fun resolveSafePickedFileName(uri: Uri, batchTs: Long, index: Int): String {
        var rawName = ""
        runCatching {
            contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                if (c.moveToFirst()) {
                    val nameIdx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    if (nameIdx >= 0) rawName = c.getString(nameIdx).orEmpty().trim()
                }
            }
        }
        val cleanName = rawName
            .substringAfterLast('/')
            .substringAfterLast('\\')
            .replace(Regex("[^A-Za-z0-9._가-힣 -]"), "_")
            .trim()
        if (cleanName.isNotEmpty() && cleanName != "." && cleanName != "..") {
            return cleanName
        }
        val mime = contentResolver.getType(uri).orEmpty()
        val ext = MimeTypeMap.getSingleton().getExtensionFromMimeType(mime)
            ?.takeIf { it.isNotBlank() }
            ?: "jpg"
        return "picked_${batchTs}_$index.$ext"
    }

    private fun pruneOldCacheEntries(dir: File, maxAgeMs: Long) {
        if (!dir.exists() || !dir.isDirectory) return
        val cutoff = System.currentTimeMillis() - maxAgeMs
        dir.listFiles()?.forEach { child ->
            if (child.lastModified() in 1 until cutoff) {
                runCatching { child.deleteRecursively() }
            }
        }
    }

    private fun buildCameraCaptureIntent(): Intent? {
        return try {
            val camDir = File(cacheDir, "camera").apply { mkdirs() }
            val photoFile = File(camDir, "capture_${System.currentTimeMillis()}.jpg")
            val photoUri = FileProvider.getUriForFile(
                this,
                "${BuildConfig.APPLICATION_ID}.fileprovider",
                photoFile
            )
            cameraPhotoFile = photoFile
            cameraPhotoUri = photoUri
            Intent(MediaStore.ACTION_IMAGE_CAPTURE).apply {
                putExtra(MediaStore.EXTRA_OUTPUT, photoUri)
                addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION or Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
        } catch (_: Exception) {
            cameraPhotoFile = null
            cameraPhotoUri = null
            null
        }
    }

    private fun enqueueNativeDownload(
        url: String,
        userAgent: String?,
        contentDisposition: String?,
        mimeType: String?,
    ) {
        try {
            val fileName = URLUtil.guessFileName(url, contentDisposition, mimeType)
            val request = DownloadManager.Request(Uri.parse(url)).apply {
                if (!mimeType.isNullOrBlank()) setMimeType(mimeType)
                val cookies = runCatching { CookieManager.getInstance().getCookie(url) }.getOrNull()
                if (!cookies.isNullOrBlank()) addRequestHeader("Cookie", cookies)
                if (!userAgent.isNullOrBlank()) addRequestHeader("User-Agent", userAgent)
                setTitle(fileName)
                setDescription("Second Bot 파일 다운로드 중…")
                setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, fileName)
            }
            val dm = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
            dm.enqueue(request)
            Toast.makeText(this, "다운로드를 시작했습니다: $fileName", Toast.LENGTH_SHORT).show()
        } catch (_: Exception) {
            runCatching { startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) }
        }
    }

    private fun isApkDownloadUri(uri: Uri, serverHost: String?): Boolean {
        val sameHost = !serverHost.isNullOrBlank() && uri.host.equals(serverHost, ignoreCase = true)
        if (!sameHost) return false
        val path = uri.path.orEmpty().lowercase()
        if (path.endsWith(".apk")) return true
        return path == "/api/app/download" || path.startsWith("/api/app/download/")
    }

    private fun performNativeHaptic(style: String) {
        val constant = when (style.lowercase()) {
            "tick" -> HapticFeedbackConstants.CLOCK_TICK
            "confirm" -> if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                HapticFeedbackConstants.CONFIRM
            } else {
                HapticFeedbackConstants.VIRTUAL_KEY
            }
            "reject" -> if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                HapticFeedbackConstants.REJECT
            } else {
                HapticFeedbackConstants.LONG_PRESS
            }
            "medium" -> HapticFeedbackConstants.LONG_PRESS
            else -> HapticFeedbackConstants.KEYBOARD_TAP
        }
        webView.performHapticFeedback(constant)
    }

    private fun launchShareSheet(title: String, text: String) {
        val sendIntent = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_SUBJECT, title)
            putExtra(Intent.EXTRA_TEXT, text)
        }
        runCatching { startActivity(Intent.createChooser(sendIntent, "공유")) }
    }

    private fun launchNativeSpeechInput() {
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, "ko-KR")
            putExtra(RecognizerIntent.EXTRA_PROMPT, "말씀해 주세요…")
        }
        try {
            speechLauncher.launch(intent)
        } catch (_: Exception) {
            Toast.makeText(this, "이 기기에서 음성 인식을 사용할 수 없습니다.", Toast.LENGTH_SHORT).show()
        }
    }

    private fun suppressSoftKeyboard() {
        if (!::rootContainer.isInitialized || !::webView.isInitialized) return
        webView.clearFocus()
        rootContainer.requestFocus()
        WindowInsetsControllerCompat(window, rootContainer).hide(WindowInsetsCompat.Type.ime())
        val imm = getSystemService(Context.INPUT_METHOD_SERVICE) as? InputMethodManager
        imm?.hideSoftInputFromWindow(webView.windowToken, 0)
    }

    private fun updateKeepScreenOn(enabled: Boolean) {
        if (enabled) {
            window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        } else {
            window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        }
    }

    private fun captureIncomingActions(intent: Intent?) {
        if (intent == null) return
        if (WidgetIntents.isVoiceLaunchIntent(intent)) {
            pendingVoiceShortcut = true
        }
        val action = intent.action
        if (action == Intent.ACTION_SEND || action == Intent.ACTION_SEND_MULTIPLE) {
            val intentCopy = Intent(intent)
            lifecycleScope.launch {
                val shared = withContext(Dispatchers.IO) {
                    SharePayloadHandler.extractFromIntent(this@MainActivity, intentCopy)
                }
                if (shared != null) {
                    pendingSharedPayload = shared
                    if (pageLoadedOnce) {
                        deliverPendingActions()
                    }
                }
            }
        }
    }

    private fun handleOpenedImageStreams(streams: List<OpenedSharedStream>) {
        if (streams.isEmpty()) return
        lifecycleScope.launch {
            val files = withContext(Dispatchers.IO) {
                streams.mapNotNull { SharePayloadHandler.readOpenedStream(it) }
            }
            if (files.isEmpty()) {
                Toast.makeText(
                    this@MainActivity,
                    "이미지를 불러오지 못했습니다. (12MB 초과 또는 읽기 실패)",
                    Toast.LENGTH_SHORT
                ).show()
                return@launch
            }
            deliverFilesToWeb(files, source = "clipboard")
        }
    }

    private fun pasteClipboardImagesAsync() {
        lifecycleScope.launch {
            val files = withContext(Dispatchers.IO) {
                SharePayloadHandler.readClipboardImages(applicationContext)
            }
            if (files.isNotEmpty()) {
                deliverFilesToWeb(files, source = "clipboard")
            }
        }
    }

    private fun deliverFilesToWeb(files: List<SharedFile>, source: String) {
        if (files.isEmpty()) return
        if (!pageLoadedOnce) {
            val prev = pendingSharedPayload
            pendingSharedPayload = SharedPayload(
                text = prev?.text.orEmpty(),
                files = (prev?.files.orEmpty()) + files
            )
            return
        }
        val filesJsonQuoted = JSONObject.quote(SharePayloadHandler.toFilesJson(files))
        val sourceQuoted = JSONObject.quote(source)
        webView.evaluateJavascript(
            "window.OshyunNativeBridge && window.OshyunNativeBridge.receiveSharedFiles && window.OshyunNativeBridge.receiveSharedFiles($filesJsonQuoted, $sourceQuoted);",
            null
        )
        performNativeHaptic("confirm")
    }

    private fun deliverPendingActions() {
        val payload = pendingSharedPayload
        if (payload != null) {
            pendingSharedPayload = null
            if (payload.text.isNotEmpty()) {
                val quoted = JSONObject.quote(payload.text)
                webView.evaluateJavascript(
                    "window.OshyunNativeBridge && window.OshyunNativeBridge.receiveSharedText && window.OshyunNativeBridge.receiveSharedText($quoted);",
                    null
                )
            }
            if (payload.files.isNotEmpty()) {
                val filesJsonQuoted = JSONObject.quote(SharePayloadHandler.toFilesJson(payload.files))
                webView.evaluateJavascript(
                    "window.OshyunNativeBridge && window.OshyunNativeBridge.receiveSharedFiles && window.OshyunNativeBridge.receiveSharedFiles($filesJsonQuoted);",
                    null
                )
            }
        }
        if (pendingVoiceShortcut) {
            pendingVoiceShortcut = false
            webView.evaluateJavascript(
                "window.OshyunNativeBridge && window.OshyunNativeBridge.startVoiceShortcut && window.OshyunNativeBridge.startVoiceShortcut();",
                null
            )
        }
    }

    private fun registerNetworkCallback() {
        if (networkCallbackRegistered) return
        runCatching {
            connectivityManager.registerDefaultNetworkCallback(networkCallback)
            networkCallbackRegistered = true
        }
    }

    private fun unregisterNetworkCallback() {
        if (!networkCallbackRegistered) return
        runCatching { connectivityManager.unregisterNetworkCallback(networkCallback) }
        networkCallbackRegistered = false
    }

    private fun requestNotificationPermissionIfNeeded(force: Boolean = false) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
        val granted = ContextCompat.checkSelfPermission(
            this,
            Manifest.permission.POST_NOTIFICATIONS
        ) == PackageManager.PERMISSION_GRANTED
        if (!granted && (force || !shouldShowRequestPermissionRationale(Manifest.permission.POST_NOTIFICATIONS))) {
            notificationPermissionLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    private fun syncFcmTokenWithServer() {
        val hasFirebase = runCatching { FirebaseApp.getApps(applicationContext).isNotEmpty() }
            .getOrDefault(false)
        if (!hasFirebase) return

        FirebaseMessaging.getInstance().token.addOnCompleteListener { task ->
            val token = if (task.isSuccessful) {
                task.result?.trim().orEmpty()
            } else {
                if (!AppPrefs.isFcmTokenSynced(applicationContext)) {
                    AppPrefs.getFcmToken(applicationContext)
                } else {
                    ""
                }
            }
            if (token.isEmpty()) return@addOnCompleteListener
            AppPrefs.setFcmToken(applicationContext, token)
            val serverUrl = AppPrefs.getServerUrl(applicationContext)
            lifecycleScope.launch {
                val ok = ServerApiClient.registerFcmToken(serverUrl, token)
                AppPrefs.setFcmTokenSynced(applicationContext, ok)
            }
        }
    }

    private fun dp(value: Int): Int =
        (value * resources.displayMetrics.density).toInt()
}
