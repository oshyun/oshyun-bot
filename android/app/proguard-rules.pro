# Keep JavascriptInterface bridge methods
-keepclassmembers class org.duckdns.oshyun.bot.AndroidJsBridge {
    @android.webkit.JavascriptInterface <methods>;
}
