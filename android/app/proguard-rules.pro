# Keep JavascriptInterface bridge methods
-keepclassmembers class app.oshyun.secondbrain.AndroidJsBridge {
    @android.webkit.JavascriptInterface <methods>;
}
