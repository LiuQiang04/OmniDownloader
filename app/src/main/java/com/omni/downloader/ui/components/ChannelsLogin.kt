package com.omni.downloader.ui.components

import android.annotation.SuppressLint
import android.webkit.CookieManager
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.omni.downloader.engine.WeChatChannels
import com.omni.downloader.ui.localization.LocalAppStrings
import kotlinx.coroutines.delay
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject
import kotlin.coroutines.resume

private const val YUANBAO = "https://yuanbao.tencent.com"

private suspend fun WebView.evaluate(script: String): String =
    suspendCancellableCoroutine { continuation ->
        evaluateJavascript(script) { result ->
            if (continuation.isActive) continuation.resume(result.orEmpty())
        }
    }

private suspend fun WebView.requestPreview(share: String, request: String): JSONObject? = withTimeoutOrNull(35_000) {
    // Re-check the active origin in JS as well as native code, including after redirects.
    val ready = """location.origin === '$YUANBAO' &&
        typeof window.${'$'}webApi?.getYbCommonHeaders === 'function' &&
        typeof window.${'$'}webApi?.setContextualRequestHeaders === 'function'"""
    while (evaluate(ready) != "true") delay(350)
    val started = evaluate("""
        (() => {
            if (!($ready)) return false;
            window.__omniChannels = null;
            ($request)(${JSONObject.quote(share)})
                .then(r => { window.__omniChannels = r; })
                .catch(() => { window.__omniChannels = {step:'failed'}; });
            return true;
        })()
    """)
    if (started != "true") return@withTimeoutOrNull null
    var result: JSONObject? = null
    while (result == null) {
        delay(300)
        val raw = evaluate("""(() => {
            if (location.origin !== '$YUANBAO') return {step:'page'};
            const reply = window.__omniChannels;
            if (reply) delete window.__omniChannels;
            return reply;
        })()""")
        if (raw.startsWith("{")) result = runCatching { JSONObject(raw) }.getOrNull()
    }
    result
}

@SuppressLint("SetJavaScriptEnabled")
@Composable
internal fun ChannelsLogin(share: String, onFinish: (String?) -> Unit) {
    val context = LocalContext.current
    val strings = LocalAppStrings.current
    val request = remember { context.assets.open("channels_yuanbao.js").bufferedReader().use { it.readText() } }
    var attempt by remember { mutableIntStateOf(0) }
    var ready by remember { mutableStateOf(false) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf(false) }
    val web = remember(context) {
        WebView(context).apply {
            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                allowFileAccess = false
                allowContentAccess = false
                mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                userAgentString = WeChatChannels.USER_AGENT
                useWideViewPort = true
                loadWithOverviewMode = true
                builtInZoomControls = true
                displayZoomControls = false
            }
            webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                    val host = request.url.host.orEmpty().lowercase()
                    return request.url.scheme != "https" || (request.isForMainFrame &&
                        host != "yuanbao.tencent.com" && !host.endsWith(".qq.com") && !host.endsWith(".tencent.com"))
                }
                override fun onPageFinished(view: WebView, url: String) {
                    if (url.startsWith("$YUANBAO/")) ready = true
                }
            }
            loadUrl("$YUANBAO/")
        }
    }
    DisposableEffect(web) {
        onDispose {
            web.stopLoading()
            web.webViewClient = WebViewClient()
            web.destroy()
        }
    }
    LaunchedEffect(web, ready, attempt) {
        if (!ready) return@LaunchedEffect
        loading = true
        error = false
        val reply = web.requestPreview(share, request)
        val preview = reply?.optString("url").orEmpty()
        if (reply?.optInt("status") in 200..299 && preview.isNotBlank()) {
            CookieManager.getInstance().flush()
            onFinish(preview)
        } else {
            error = reply?.optString("step") != "account" || attempt > 0
            loading = false
        }
    }
    Dialog(onDismissRequest = { onFinish(null) }, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Surface(Modifier.fillMaxSize()) {
            Column(Modifier.fillMaxSize().systemBarsPadding().imePadding()) {
                Text(strings.channelsLogin, Modifier.padding(16.dp), style = MaterialTheme.typography.titleLarge)
                Text(if (error) strings.channelsUnavailable else strings.channelsHint,
                    Modifier.padding(horizontal = 16.dp), style = MaterialTheme.typography.bodyMedium)
                if (loading || !ready) LinearProgressIndicator(Modifier.fillMaxWidth())
                AndroidView(factory = { web }, modifier = Modifier.weight(1f).fillMaxWidth())
                Row(Modifier.fillMaxWidth().padding(12.dp), horizontalArrangement = Arrangement.SpaceBetween) {
                    TextButton(onClick = { onFinish(null) }) { Text(strings.cancel) }
                    Button(enabled = !loading, onClick = {
                        if (web.url?.startsWith("$YUANBAO/") != true || !ready) {
                            ready = false
                            web.loadUrl("$YUANBAO/")
                        }
                        attempt++
                    }) { Text(strings.channelsContinue) }
                }
            }
        }
    }
}
