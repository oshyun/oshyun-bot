package app.oshyun.secondbrain

import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.widget.ProgressBar
import android.widget.Toast
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.FileProvider
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.security.MessageDigest
import java.util.Locale

data class AppReleaseInfo(
    val versionCode: Int,
    val versionName: String,
    val filename: String,
    val sha256: String,
    val fileSize: Long,
    val changelog: String,
    val downloadUrl: String,
)

/** 서버 `/api/app/version` 확인, APK 다운로드, SHA-256 검증 및 원터치 인플레이스 업그레이드를 담당한다. */
object AppUpdater {
    @Volatile
    private var pendingApkFile: File? = null

    @Volatile
    private var isChecking = false

    @Volatile
    private var isDownloading = false

    fun checkForUpdate(activity: AppCompatActivity, silent: Boolean) {
        if (isChecking || activity.isFinishing || activity.isDestroyed) return
        isChecking = true
        val serverUrl = AppPrefs.getServerUrl(activity)
        activity.lifecycleScope.launch {
            try {
                val json = ServerApiClient.fetchLatestVersion(serverUrl)
                if (json == null || !json.optBoolean("ok", false)) {
                    if (!silent) toast(activity, "업데이트 정보를 가져오지 못했습니다.")
                    return@launch
                }
                if (!json.optBoolean("available", false)) {
                    if (!silent) toast(activity, "배포된 업데이트가 없습니다.")
                    return@launch
                }
                val info = AppReleaseInfo(
                    versionCode = json.optInt("versionCode", 0),
                    versionName = json.optString("versionName", ""),
                    filename = json.optString("filename", "second-bot.apk"),
                    sha256 = json.optString("sha256", "").lowercase(Locale.ROOT),
                    fileSize = json.optLong("fileSize", 0L),
                    changelog = json.optString("changelog", ""),
                    downloadUrl = json.optString("downloadUrl", "/api/app/download"),
                )
                if (info.versionCode <= BuildConfig.VERSION_CODE) {
                    if (!silent) {
                        toast(activity, "최신 버전입니다 (v${BuildConfig.VERSION_NAME}).")
                    }
                    return@launch
                }
                if (activity.isFinishing || activity.isDestroyed) return@launch
                showUpdatePromptDialog(activity, info)
            } finally {
                isChecking = false
            }
        }
    }

    private fun showUpdatePromptDialog(activity: AppCompatActivity, info: AppReleaseInfo) {
        val sizeMb = if (info.fileSize > 0L) {
            String.format(Locale.ROOT, "%.1f MB", info.fileSize / (1024.0 * 1024.0))
        } else {
            ""
        }
        val msg = buildString {
            append("현재 버전: v${BuildConfig.VERSION_NAME} (build ${BuildConfig.VERSION_CODE})\n")
            append("새 버전: v${info.versionName} (build ${info.versionCode})")
            if (sizeMb.isNotEmpty()) append(" · $sizeMb")
            if (info.changelog.isNotBlank()) {
                append("\n\n변경사항:\n")
                append(info.changelog)
            }
        }
        AlertDialog.Builder(activity)
            .setTitle("새 업데이트가 있습니다")
            .setMessage(msg)
            .setPositiveButton("지금 업데이트") { _, _ -> downloadAndInstall(activity, info) }
            .setNegativeButton("나중에", null)
            .show()
    }

    private fun downloadAndInstall(activity: AppCompatActivity, info: AppReleaseInfo) {
        val updatesDir = File(activity.cacheDir, "updates").apply { mkdirs() }
        val targetFile = File(updatesDir, "second-bot-v${info.versionName}-c${info.versionCode}.apk")
        downloadAndLaunchApk(
            activity = activity,
            dialogTitle = "v${info.versionName} 다운로드 중…",
            downloadUrl = info.downloadUrl,
            targetFile = targetFile,
            expectedSha256 = info.sha256,
        )
    }

    fun installFromUrl(
        activity: AppCompatActivity,
        url: String,
        suggestedFilename: String = "second-bot-update.apk",
    ) {
        val cleanUrl = url.trim()
        if (cleanUrl.isEmpty() || activity.isFinishing || activity.isDestroyed) return
        val safeName = suggestedFilename.trim().ifEmpty { "second-bot-update.apk" }
            .replace(Regex("[^a-zA-Z0-9._-]"), "_")
            .let { if (it.endsWith(".apk", ignoreCase = true)) it else "$it.apk" }
        val updatesDir = File(activity.cacheDir, "updates").apply { mkdirs() }
        val targetFile = File(updatesDir, safeName)
        downloadAndLaunchApk(
            activity = activity,
            dialogTitle = "APK 다운로드 중…",
            downloadUrl = cleanUrl,
            targetFile = targetFile,
            expectedSha256 = "",
        )
    }

    private fun downloadAndLaunchApk(
        activity: AppCompatActivity,
        dialogTitle: String,
        downloadUrl: String,
        targetFile: File,
        expectedSha256: String,
    ) {
        if (isDownloading || activity.isFinishing || activity.isDestroyed) return
        isDownloading = true

        val progressBar = ProgressBar(activity, null, android.R.attr.progressBarStyleHorizontal).apply {
            isIndeterminate = true
            max = 100
            val pad = (24 * activity.resources.displayMetrics.density).toInt()
            setPadding(pad, pad / 2, pad, pad / 2)
        }
        val dialog = AlertDialog.Builder(activity)
            .setTitle(dialogTitle)
            .setMessage("잠시만 기다려 주세요.")
            .setView(progressBar)
            .setCancelable(false)
            .create()
        dialog.show()

        // 이전 임시 APK 정리
        targetFile.parentFile?.listFiles()?.forEach { runCatching { it.delete() } }
        val serverUrl = AppPrefs.getServerUrl(activity)

        activity.lifecycleScope.launch {
            try {
                var lastPct = -1
                val ok = ServerApiClient.downloadFile(serverUrl, downloadUrl, targetFile) { done, total ->
                    if (total > 0L) {
                        val pct = ((done * 100L) / total).toInt().coerceIn(0, 100)
                        if (pct != lastPct) {
                            lastPct = pct
                            activity.runOnUiThread {
                                if (!activity.isFinishing && !activity.isDestroyed && dialog.isShowing) {
                                    progressBar.isIndeterminate = false
                                    progressBar.progress = pct
                                    dialog.setMessage("$pct% 다운로드 완료")
                                }
                            }
                        }
                    }
                }
                if (activity.isFinishing || activity.isDestroyed) {
                    return@launch
                }
                if (!ok || !targetFile.exists()) {
                    toast(activity, "APK 다운로드에 실패했습니다.")
                    return@launch
                }

                val isValidApk = withContext(Dispatchers.IO) { isLikelyApkFile(targetFile) }
                if (!isValidApk) {
                    runCatching { targetFile.delete() }
                    toast(activity, "유효한 APK 파일이 아닙니다. 로그인 상태를 확인해 주세요.")
                    return@launch
                }

                if (expectedSha256.isNotBlank()) {
                    val actualHash = withContext(Dispatchers.IO) { sha256Hex(targetFile) }
                    if (!actualHash.equals(expectedSha256, ignoreCase = true)) {
                        runCatching { targetFile.delete() }
                        toast(activity, "파일 무결성 검증(SHA-256)에 실패했습니다.")
                        return@launch
                    }
                }

                runCatching { if (dialog.isShowing) dialog.dismiss() }
                launchInstaller(activity, targetFile)
            } finally {
                runCatching { if (dialog.isShowing) dialog.dismiss() }
                isDownloading = false
            }
        }
    }

    private fun isLikelyApkFile(file: File): Boolean {
        if (!file.exists() || file.length() < 4L) return false
        return runCatching {
            file.inputStream().use { input ->
                val header = ByteArray(2)
                input.read(header) == 2 && header[0] == 0x50.toByte() && header[1] == 0x4B.toByte()
            }
        }.getOrDefault(false)
    }

    private fun launchInstaller(activity: AppCompatActivity, apkFile: File) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
            !activity.packageManager.canRequestPackageInstalls()
        ) {
            pendingApkFile = apkFile
            AlertDialog.Builder(activity)
                .setTitle("앱 설치 권한 필요")
                .setMessage("자동 업데이트를 설치하려면 '이 출처의 앱 허용' 권한이 필요합니다.")
                .setPositiveButton("설정으로 이동") { _, _ ->
                    val intent = Intent(
                        Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:${activity.packageName}")
                    )
                    runCatching { activity.startActivity(intent) }
                }
                .setNegativeButton("취소") { _, _ -> pendingApkFile = null }
                .show()
            return
        }

        pendingApkFile = null
        val uri = FileProvider.getUriForFile(
            activity,
            "${BuildConfig.APPLICATION_ID}.fileprovider",
            apkFile
        )
        val installIntent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(uri, "application/vnd.android.package-archive")
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        runCatching {
            activity.startActivity(installIntent)
        }.onFailure {
            toast(activity, "설치 화면을 열지 못했습니다.")
        }
    }

    fun resumePendingInstallIfReady(activity: AppCompatActivity) {
        val file = pendingApkFile ?: return
        if (!file.exists()) {
            pendingApkFile = null
            return
        }
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O ||
            activity.packageManager.canRequestPackageInstalls()
        ) {
            launchInstaller(activity, file)
        }
    }

    private fun sha256Hex(file: File): String {
        val md = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buf = ByteArray(16 * 1024)
            while (true) {
                val n = input.read(buf)
                if (n <= 0) break
                md.update(buf, 0, n)
            }
        }
        return md.digest().joinToString("") { "%02x".format(it) }
    }

    private fun toast(activity: AppCompatActivity, msg: String) {
        if (!activity.isFinishing && !activity.isDestroyed) {
            Toast.makeText(activity, msg, Toast.LENGTH_LONG).show()
        }
    }
}
