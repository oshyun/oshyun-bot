package app.oshyun.secondbrain.voice

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.widget.Toast

/**
 * 갤럭시 One UI '측면 버튼 두 번 누르기 > 앱 열기'는 패키지명 단위로 앱을 중복 제거하므로,
 * 별도 패키지(app.oshyun.secondbrain.voice)의 초경량 런처 앱으로 등록되어
 * 본체(app.oshyun.secondbrain)의 음성 모드(oshyun://voice)로 즉시 직행한다.
 */
class VoiceLauncherActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        val target = Intent(Intent.ACTION_VIEW, Uri.parse("oshyun://voice?room=__core__")).apply {
            `package` = MAIN_APP_PACKAGE
            addFlags(
                Intent.FLAG_ACTIVITY_NEW_TASK or
                    Intent.FLAG_ACTIVITY_CLEAR_TOP or
                    Intent.FLAG_ACTIVITY_SINGLE_TOP,
            )
        }
        try {
            startActivity(target)
        } catch (_: ActivityNotFoundException) {
            Toast.makeText(
                this,
                "second-bot 앱이 설치되어 있지 않습니다.",
                Toast.LENGTH_SHORT,
            ).show()
        }
        finish()
    }

    companion object {
        private const val MAIN_APP_PACKAGE = "app.oshyun.secondbrain"
    }
}
