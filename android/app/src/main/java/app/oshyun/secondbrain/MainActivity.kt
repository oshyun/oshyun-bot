package app.oshyun.secondbrain

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.webkit.CookieManager
import android.webkit.PermissionRequest
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.lifecycle.lifecycleScope
import com.google.firebase.FirebaseApp
import com.google.firebase.messaging.FirebaseMessaging
import kotlinx.coroutines.launch
import org.json.JSONObject

class MainActivity : AppCompatActivity() {

    private lateinit var webView: WebView
    private var filePathCallback: ValueCallback<Array<Uri>>? = null
    private var pendingPermissionRequest: PermissionRequest? = null
    private var pageLoadedOnce = false
    private var checkedUpdateOnLaunch = false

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
            val uris = WebChromeClient.FileChooserParams.parseResult(result.resultCode, result.data)
            callback.onReceiveValue(uris)
        }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        NotificationChannels.ensureAll(this)
        requestNotificationPermissionIfNeeded()

        webView = WebView(this)
        setContentView(webView)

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
        )
        webView.addJavascriptInterface(bridge, "OshyunAndroid")

        webView.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                val uri = request?.url ?: return false
                val serverHost = Uri.parse(AppPrefs.getServerUrl(this@MainActivity)).host
                if (uri.host == serverHost) {
                    return false
                }
                return runCatching {
                    startActivity(Intent(Intent.ACTION_VIEW, uri))
                    true
                }.getOrDefault(false)
            }

            override fun onPageFinished(view: WebView?, url: String?) {
                super.onPageFinished(view, url)
                pageLoadedOnce = true
                CookieManager.getInstance().flush()
                val loadedPath = url?.let { Uri.parse(it).path }.orEmpty()
                if (!loadedPath.startsWith("/login")) {
                    syncFcmTokenWithServer()
                    if (!checkedUpdateOnLaunch) {
                        checkedUpdateOnLaunch = true
                        AppUpdater.checkForUpdate(this@MainActivity, silent = true)
                    }
                }
            }
        }

        webView.webChromeClient = object : WebChromeClient() {
            override fun onPermissionRequest(request: PermissionRequest?) {
                if (request == null) return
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
                val intent = fileChooserParams?.createIntent()
                    ?: Intent(Intent.ACTION_GET_CONTENT).apply {
                        addCategory(Intent.CATEGORY_OPENABLE)
                        type = "*/*"
                    }
                return try {
                    fileChooserLauncher.launch(intent)
                    true
                } catch (_: Exception) {
                    this@MainActivity.filePathCallback = null
                    false
                }
            }
        }

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (webView.canGoBack()) {
                    webView.goBack()
                } else {
                    isEnabled = false
                    onBackPressedDispatcher.onBackPressed()
                }
            }
        })

        val initialRoomId = intent?.getStringExtra(NotificationHelper.EXTRA_ROOM_ID).orEmpty().trim()
        val baseUrl = AppPrefs.getServerUrl(this).trimEnd('/')
        val startUrl = if (initialRoomId.isNotEmpty()) {
            NotificationHelper.cancelRoomNotification(this, initialRoomId)
            AppState.activeRoomId = initialRoomId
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
        val roomId = intent.getStringExtra(NotificationHelper.EXTRA_ROOM_ID).orEmpty().trim()
        if (roomId.isNotEmpty()) {
            NotificationHelper.cancelRoomNotification(this, roomId)
            if (AppPrefs.getNotificationMode(this) == "background") {
                NotificationHelper.cancelProgressNotification(this, roomId)
            }
            AppState.activeRoomId = roomId
            if (pageLoadedOnce) {
                val quoted = JSONObject.quote(roomId)
                webView.evaluateJavascript(
                    "window.OshyunNativeBridge && window.OshyunNativeBridge.openRoom($quoted);",
                    null
                )
            } else {
                val baseUrl = AppPrefs.getServerUrl(this).trimEnd('/')
                webView.loadUrl("$baseUrl/?room=${Uri.encode(roomId)}")
            }
        }
    }

    override fun onResume() {
        super.onResume()
        AppState.isForeground = true
        if (AppState.activeRoomId.isNotEmpty()) {
            NotificationHelper.cancelRoomNotification(this, AppState.activeRoomId)
            if (AppPrefs.getNotificationMode(this) == "background") {
                NotificationHelper.cancelProgressNotification(this, AppState.activeRoomId)
            }
        }
        AppUpdater.resumePendingInstallIfReady(this)
    }

    override fun onPause() {
        AppState.isForeground = false
        // 포그라운드에서 질문 후 홈으로 나간 경우 즉시 진행 중 알림 표시
        if (AppPrefs.getNotificationMode(this) != "off") {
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
        CookieManager.getInstance().flush()
        super.onPause()
    }

    override fun onDestroy() {
        filePathCallback?.onReceiveValue(null)
        filePathCallback = null
        webView.destroy()
        super.onDestroy()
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
            if (!task.isSuccessful) return@addOnCompleteListener
            val token = task.result?.trim().orEmpty()
            if (token.isEmpty()) return@addOnCompleteListener
            AppPrefs.setFcmToken(applicationContext, token)
            val serverUrl = AppPrefs.getServerUrl(applicationContext)
            lifecycleScope.launch {
                ServerApiClient.registerFcmToken(serverUrl, token)
            }
        }
    }
}
