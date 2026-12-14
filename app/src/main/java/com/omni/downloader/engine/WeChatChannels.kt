package com.omni.downloader.engine

import com.omni.downloader.data.model.FormatOption
import com.omni.downloader.data.model.VideoMetadata
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.net.URI
import java.net.URLDecoder
import java.util.UUID
import java.util.concurrent.TimeUnit

/** The Yuanbao WebView retains its own session. Finder only receives its preview parameters. */
internal object WeChatChannels {
    const val SITE = "微信视频号"
    private const val ORIGIN = "https://channels.weixin.qq.com"
    private const val PAGE = "$ORIGIN/finder-preview/pages/feed"
    private val client by lazy {
        OkHttpClient.Builder().proxySelector(NetworkProxy).followRedirects(false).followSslRedirects(false)
            .callTimeout(25, TimeUnit.SECONDS).build()
    }

    class UnsupportedPost : Exception()

    private fun URI.parameter(name: String): String? =
        rawQuery.orEmpty().split('&').filter { it.substringBefore('=') == name }.singleOrNull()
            ?.substringAfter('=', "")?.takeIf { it.isNotBlank() }
            ?.let { URLDecoder.decode(it.replace("+", "%2B"), "UTF-8") }

    fun shareUrl(raw: String): String? = runCatching {
        val uri = URI(raw)
        if (uri.scheme !in listOf("https", "http") || uri.rawAuthority != uri.host) return null
        val id = when (uri.host?.lowercase()) {
            "weixin.qq.com", "www.weixin.qq.com" ->
                uri.rawPath.takeIf { it.startsWith("/sph/") }?.removePrefix("/sph/")?.removeSuffix("/")
            "channels.weixin.qq.com" ->
                if (uri.rawPath.removeSuffix("/") == "/finder-preview/pages/sph") uri.parameter("id") else null
            else -> null
        }
        id?.takeIf { it.matches(Regex("[A-Za-z0-9_-]{1,128}")) }?.let { "https://weixin.qq.com/sph/$it" }
    }.getOrNull()

    internal fun feedRequest(preview: String): Request {
        val uri = URI(preview)
        require(preview.substringBefore('#').substringBefore('?').removeSuffix("/") == PAGE)
        val token = requireNotNull(uri.parameter("token"))
        val eid = requireNotNull(uri.parameter("eid"))
        val page = PAGE.toHttpUrl().newBuilder()
            .addQueryParameter("entry_card_type", "48").addQueryParameter("comment_scene", "39")
            .addQueryParameter("appid", "0").addQueryParameter("token", token)
            .addQueryParameter("entry_scene", "0").addQueryParameter("eid", eid).build()
        val endpoint = "$ORIGIN/finder-preview/api/feed/get_feed_info".toHttpUrl().newBuilder()
            .addQueryParameter("_rid", System.currentTimeMillis().div(1000).toString(16) + "-" + UUID.randomUUID().toString().take(8))
            .addQueryParameter("_pageUrl", PAGE).build()
        val payload = JSONObject().put("exportId", eid).put("baseReq", JSONObject().put("generalToken", token))
        return Request.Builder().url(endpoint).header("Origin", ORIGIN).header("Referer", page.toString())
            .header("Accept", "application/json, text/plain, */*").header("Accept-Language", "zh-CN,zh;q=0.9")
            .header("User-Agent", USER_AGENT)
            .post(payload.toString().toRequestBody("application/json".toMediaType())).build()
    }

    suspend fun resolve(share: String, preview: String): VideoMetadata = withContext(Dispatchers.IO) {
        client.newCall(feedRequest(preview)).execute().use { response ->
            check(response.isSuccessful) // Finder also returns HTTP 201.
            val body = requireNotNull(response.body)
            val limit = 4L * 1024 * 1024
            check(!body.source().request(limit + 1))
            parse(share, JSONObject(body.string()))
        }
    }

    internal fun mediaUrl(raw: String, cover: Boolean = false): String? = runCatching {
        val decoded = if (raw.startsWith("http%3A", true) || raw.startsWith("https%3A", true))
            URLDecoder.decode(raw.replace("+", "%2B"), "UTF-8") else raw
        val uri = URI(if (decoded.startsWith("//")) "https:$decoded" else decoded)
        val host = uri.host?.lowercase() ?: return null
        if (uri.scheme !in listOf("http", "https") || uri.rawUserInfo != null ||
            uri.port !in setOf(-1, if (uri.scheme == "https") 443 else 80)) return null
        if (!host.endsWith(".video.qq.com") && host !in setOf("findervideo.tc.qq.com", "wxapp.tc.qq.com") &&
            !(cover && (host.endsWith(".qpic.cn") || host.endsWith(".qlogo.cn")))) return null
        val path = uri.path.lowercase()
        if (path in setOf("", "/", "/0.mp4", "/1.mp4")) return null
        if (!cover && (path.startsWith("/thumb") || Regex("""\.(jpg|jpeg|png|gif|webp)$""").containsMatchIn(path))) return null
        "https://$host" + uri.rawPath + (uri.rawQuery?.let { "?$it" } ?: "")
    }.getOrNull()

    internal fun parse(share: String, response: JSONObject): VideoMetadata {
        val data = response.getJSONObject("data")
        val feed = data.optJSONObject("feedInfo") ?: data.getJSONObject("object").getJSONObject("objectDesc")
        for (obj in listOf(response, data, feed)) {
            check(obj.optInt("errCode", 0) == 0)
            obj.optJSONObject("errMsg")?.let {
                check(it.optInt("type") == 0 && it.optString("title").isBlank() && it.optString("content").isBlank())
            }
        }
        if (feed.optInt("mediaType") in setOf(2, 9)) throw UnsupportedPost()
        val cover = mediaUrl(feed.optString("coverUrl"), true).orEmpty()
        val formats = mutableListOf<FormatOption>()
        fun add(id: String, codec: String, stream: JSONObject, candidate: String) {
            val url = mediaUrl(candidate) ?: return
            if (url == cover || formats.any { it.sourceUrl == url }) return
            formats += FormatOption("wx_$id", SITE, width = stream.optInt("width", stream.optInt("videoWidth")),
                height = stream.optInt("height", stream.optInt("videoHeight")), vcodec = codec,
                sourceUrl = url, sourceHeaders = mapOf("Referer" to "$ORIGIN/", "User-Agent" to USER_AGENT))
        }
        for ((key, codec) in listOf("h264" to "avc1", "h265" to "hev1")) {
            val stream = feed.opt(key + "VideoInfo")
            if (stream is JSONObject) add(key, codec, stream, stream.optString("videoUrl").ifBlank { stream.optString("url") })
            if (stream is String) add(key, codec, feed, stream)
        }
        add("default", "", feed, feed.optString("videoUrl"))
        add("original", "", feed, feed.optString("originVideoUrl"))
        val media = feed.optJSONArray("media")
        if (feed.optInt("mediaType") == 4 && media?.length() == 1) {
            val item = media.optJSONObject(0)
            if (item != null && item.optString("decodeKey") in listOf("", "0")) {
                add("media", "", item, item.optString("url") + item.optString("urlToken"))
            }
        }
        check(formats.isNotEmpty())
        val id = share.substringAfterLast('/')
        return VideoMetadata(url = share, title = feed.optString("description").trim().take(240).ifBlank { "$SITE $id" },
            siteName = SITE, mediaId = "wx-sph-$id", author = data.optJSONObject("authorInfo")?.optString("nickname").orEmpty(),
            thumbnailUrl = cover, availableVideoFormats = formats)
    }

    const val USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
}
