package com.omni.downloader.engine

import com.omni.downloader.data.model.DownloadType
import com.omni.downloader.data.model.FormatOption
import com.omni.downloader.data.model.VideoMetadata
import com.omni.downloader.ui.model.canDownloadImmediately
import com.omni.downloader.ui.model.resolutionChoices
import okio.Buffer
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class ChannelsDownloadTest {
    private val share = "https://weixin.qq.com/sph/AbCd0123_X"
    private val preview = "https://channels.weixin.qq.com/finder-preview/pages/feed?eid=ABC%2B1&token=A+B%2fC"
    private val video = "https://findervideo.tc.qq.com/a.mp4?token=A+B%2fC"
    private val mode = DownloadType.VIDEO_WITH_AUDIO

    @Test fun canonicalShareAndScopedPreview() {
        assertEquals(share, WeChatChannels.shareUrl("$share?tracking=removed"))
        assertEquals(share, WeChatChannels.shareUrl("https://channels.weixin.qq.com/finder-preview/pages/sph?id=AbCd0123_X"))
        assertNull(WeChatChannels.shareUrl("https://weixin.qq.com.example.com/sph/AbCd0123_X"))
        assertNull(WeChatChannels.shareUrl("https://me@weixin.qq.com/sph/test"))
        assertNull(WeChatChannels.shareUrl("$share/other"))
        assertThrows(IllegalArgumentException::class.java) { WeChatChannels.feedRequest(preview.replace("qq.com", "example.com")) }
        assertThrows(IllegalArgumentException::class.java) { WeChatChannels.feedRequest("$preview&eid=extra") }
        val request = WeChatChannels.feedRequest(preview)
        assertEquals("channels.weixin.qq.com", request.url.host)
        assertNull(request.header("Cookie"))
        val buffer = Buffer()
        request.body!!.writeTo(buffer)
        val payload = JSONObject(buffer.readUtf8())
        assertEquals("ABC+1", payload.getString("exportId"))
        assertEquals("A+B/C", payload.getJSONObject("baseReq").getString("generalToken"))
    }

    private fun feed(info: JSONObject) = JSONObject().put("data", JSONObject().put("feedInfo", info))

    @Test fun unknownSizeVariantsBecomeOneDownloadWithoutCredentials() {
        val raw = WeChatChannels.parse(share, feed(JSONObject().put("mediaType", 4)
            .put("h265VideoInfo", video.replace("a.mp4", "b.mp4"))
            .put("h264VideoInfo", JSONObject().put("videoUrl", video.replace("https:", "http:")))))
        assertEquals(2, raw.availableVideoFormats.size)
        val projected = raw.resolutionChoices("mp4")
        assertTrue(projected.canDownloadImmediately(mode))
        val chosen = projected.availableVideoFormats.single()
        assertEquals("wx_h264", chosen.formatId)
        assertEquals(video, chosen.sourceUrl)
        assertEquals(setOf("User-Agent", "Referer"), chosen.sourceHeaders.keys)
        assertFalse(projected.canDownloadImmediately(DownloadType.AUDIO_ONLY))
        assertFalse(projected.copy(multiMediaList = listOf(raw, raw)).canDownloadImmediately(mode))
    }

    @Test fun unsupportedPostsAndUntrustedMediaAreRejected() {
        for (type in listOf(2, 9)) assertThrows(WeChatChannels.UnsupportedPost::class.java) {
            WeChatChannels.parse(share, feed(JSONObject().put("mediaType", type).put("videoUrl", video)))
        }
        assertNull(WeChatChannels.mediaUrl(video.replace("qq.com", "qq.com.example.org")))
        assertNull(WeChatChannels.mediaUrl(video.replace("a.mp4", "1.mp4")))
        assertNull(WeChatChannels.mediaUrl(video.replace("a.mp4", "thumb.jpg")))
        assertNull(WeChatChannels.mediaUrl("https://other.example.com@findervideo.tc.qq.com/a.mp4"))
    }

    @Test fun publicPageFallbackKeepsEachPlayerAndSkipsAlternateEncodings() {
        val page = "https://example.org/videos/index.html"
        val video = WebPageVideos.fromHtml(page, """
            <div data-config='{"video":{"url":"a.mp4"},"video_h265":{"url":"alt.mp4"}}'></div>
            <div data-config="{&quot;video&quot;:{&quot;url&quot;:&quot;/b.m3u8&quot;}}"></div>
            <div data-config='{"video":{"url":"skip.mp4","drm":true}}'></div>
        """)!!
        assertEquals(listOf("https://example.org/videos/a.mp4", "https://example.org/b.m3u8"), video.multiMediaList.map { it.url })
        assertFalse(video.canDownloadImmediately(mode))
    }

    @Test fun differentResolutionsWaitForSelection() {
        val f = FormatOption("avc", "1080p", 1080, 1920, vcodec = "avc1")
        val item = VideoMetadata(share, "test", availableVideoFormats = listOf(
            f.copy(formatId = "hevc", vcodec = "hevc"), f, f.copy(formatId = "lo", width = 1280, height = 720),
            f.copy(formatId = "best", isSynthetic = true, width = 0, height = 0, resolutionLabel = "best")))
        val choices = item.resolutionChoices("mp4")
        assertEquals(listOf("1080p", "720p"), choices.availableVideoFormats.map { it.resolutionLabel })
        assertEquals(listOf("avc", "lo"), choices.availableVideoFormats.map { it.formatId })
        assertFalse(choices.canDownloadImmediately(mode))
    }
}
