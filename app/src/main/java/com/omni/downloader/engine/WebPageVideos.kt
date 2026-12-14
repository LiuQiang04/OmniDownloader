package com.omni.downloader.engine

import com.omni.downloader.data.model.FormatOption
import com.omni.downloader.data.model.VideoMetadata
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/** Fallback for ordinary pages whose player configuration is invisible to the generic extractor. */
internal object WebPageVideos {
    private val player = Regex("""\bdata-config\s*=\s*(?:"([^"]{1,131072})"|'([^']{1,131072})')""", RegexOption.IGNORE_CASE)
    private val videoPath = Regex("""\.(mp4|m4v|webm|m3u8|mpd)$""", RegexOption.IGNORE_CASE)
    private val client by lazy {
        OkHttpClient.Builder().proxySelector(NetworkProxy).callTimeout(10, TimeUnit.SECONDS)
            .followRedirects(false).build()
    }

    fun readPage(url: String): VideoMetadata? = runCatching {
        val page = url.toHttpUrlOrNull() ?: return null
        if (videoPath.containsMatchIn(page.encodedPath)) return null
        val request = Request.Builder().url(page).header("Accept", "text/html").build()
        client.newCall(request).execute().use { response ->
            if (!response.isSuccessful || response.header("Content-Type")?.contains("html", true) != true) return null
            val html = response.peekBody(2L * 1024 * 1024).string()
            fromHtml(url, html)
        }
    }.getOrNull()

    internal fun fromHtml(page: String, html: String): VideoMetadata? {
        val sources = JSONArray()
        for (match in player.findAll(html).take(60)) {
            val encoded = match.groupValues[1].ifBlank { match.groupValues[2] }
            val decoded = encoded.replace("&quot;", "\"").replace("&#34;", "\"").replace("&amp;", "&")
            val config = runCatching { JSONObject(decoded) }.getOrNull() ?: continue
            if (config.optBoolean("drm")) continue
            for (key in listOf("video", "video_h265")) {
                val clip = config.optJSONObject(key) ?: continue
                if (clip.optBoolean("drm")) continue
                val raw = clip.optString("url")
                if (supported(page, raw) != null) {
                    sources.put(raw)
                    break
                }
            }
        }
        return fromSources(page, sources)
    }

    private fun supported(page: String, raw: String): String? {
        val source = page.toHttpUrlOrNull()?.resolve(raw) ?: return null
        if (source.username.isNotEmpty() || source.password.isNotEmpty() || raw.isBlank()) return null
        if (!videoPath.containsMatchIn(source.encodedPath)) return null
        return source.newBuilder().fragment(null).build().toString()
    }

    fun fromSources(page: String, sources: JSONArray): VideoMetadata? {
        val base = page.toHttpUrlOrNull() ?: return null
        val urls = (0 until minOf(60, sources.length())).mapNotNull { supported(page, sources.optString(it)) }.distinct()
        val videos = urls.mapIndexed { i, url ->
            val title = base.host + " - " + (i + 1)
            val file = url.toHttpUrlOrNull() ?: return null
            // yt-dlp handles DASH manifests. MP4 and HLS use the direct transfer path.
            if (file.encodedPath.endsWith(".mpd", true)) VideoMetadata(url, title, siteName = base.host)
            else VideoMetadata(url, title, siteName = base.host, availableVideoFormats = listOf(
                FormatOption("page_video", "Video", sourceUrl = url,
                    sourceHeaders = mapOf("Referer" to base.newBuilder().query(null).fragment(null).build().toString()))
            ))
        }
        return when (videos.size) {
            0 -> null
            1 -> videos.single()
            else -> VideoMetadata(page, base.host, siteName = base.host, multiMediaList = videos)
        }
    }

    const val READ_PLAYERS = """(() => {
        const urls = [];
        for (const el of document.querySelectorAll('[data-config]')) {
            try {
                const c = JSON.parse(el.dataset.config);
                if (c.drm) continue;
                const v = [c.video, c.video_h265].find(x => x && !x.drm && x.url);
                if (v) urls.push(new URL(v.url, document.baseURI).href);
            } catch (_) {}
        }
        for (const el of document.querySelectorAll('video')) {
            if (el.mediaKeys) continue;
            const url = [el.currentSrc, el.src, ...Array.from(el.querySelectorAll('source'), s => s.src)]
                .find(x => /^https?:\/\//i.test(x));
            if (url) urls.push(url);
        }
        return [...new Set(urls)].slice(0, 60);
    })()"""
}
