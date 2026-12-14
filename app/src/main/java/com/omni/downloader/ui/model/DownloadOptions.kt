package com.omni.downloader.ui.model

import com.omni.downloader.data.model.FormatOption
import com.omni.downloader.data.model.VideoMetadata
import java.util.Locale

/** A muxed source can contain audio without a separate audio-only rendition. */
internal fun VideoMetadata.supportsAudioExtraction(): Boolean =
    availableAudioFormats.any { !it.isSynthetic } || availableVideoFormats.any {
        !it.isSynthetic && !it.isVideoOnly && it.acodec.isNotBlank() && !it.acodec.equals("none", true)
    }

/** Ugoira MP4/GIF/ZIP are export choices, not competing source qualities. */
internal fun VideoMetadata.hasSourceQualityChoices(): Boolean = availableVideoFormats.any {
    it.height > 0 && !it.isSynthetic && !it.formatId.startsWith("ugoira_")
}

/** Show only source dimensions, output container and known size; never invent an estimate. */
internal fun formatDisplaySummary(format: FormatOption, alternatives: List<FormatOption> = emptyList(),
                                  strings: com.omni.downloader.ui.localization.AppStrings = com.omni.downloader.ui.localization.ZhHansStrings): String {
    // An adaptive choice is a quality intent, not a distinct unmeasured stream.
    // Real unknown URLs must never inherit another stream's dimensions.
    val reference = if (format.isSynthetic && (format.width <= 0 || format.height <= 0))
        alternatives.filter { !it.isSynthetic && it.width > 0 && it.height > 0 && !it.isAudioOnly }
            .maxByOrNull { it.width.toLong() * it.height } else null
    val shown = reference ?: format
    val dimensions = if (shown.width > 0 && shown.height > 0) "${shown.width}×${shown.height}" else strings.resolutionPending
    val container = if (format.formatId == "ugoira_zip") "ZIP + JSON" else format.ext.uppercase(Locale.ROOT).ifBlank { strings.formatPending }
    return "$dimensions · $container · ${shown.approximateSize.ifBlank { strings.sizePending }}"
}

/** Keep the actual format identity and signed source URL behind each displayed resolution. */
internal fun VideoMetadata.resolutionChoices(container: String): VideoMetadata {
    val choices = availableVideoFormats.filterNot { it.isAudioOnly }
    if (choices.any { it.formatId.startsWith("ugoira_") }) return this
    fun edge(f: FormatOption): Int {
        if (f.width > 0 && f.height > 0) return minOf(f.width, f.height)
        if (f.height > 0 || f.width > 0) return maxOf(f.height, f.width)
        val label = f.resolutionLabel.trim().lowercase(Locale.ROOT)
        return Regex("""(?:^|\D)(\d{3,4})p\b""").find(label)?.groupValues?.get(1)?.toIntOrNull()
            ?: label.toIntOrNull() ?: when (label) {
                "8k" -> 4320
                "6k" -> 3240
                "5k" -> 2880
                "4k" -> 2160
                "2k" -> 1440
                else -> 0
            }
    }
    val ranking = compareBy<FormatOption> { !it.isSynthetic }.thenBy {
        val codec = it.vcodec.lowercase(Locale.ROOT)
        if (container == "webm") codec.startsWith("vp") || codec.startsWith("av01")
        else codec.startsWith("avc") || codec.startsWith("h264") || codec.startsWith("h.264")
    }.thenBy { it.ext == container }.thenBy { it.fps }.thenBy { it.videoBitrateKbps }
    val groups = choices.groupBy(::edge)
    val formats = groups.keys.filter { it > 0 || groups.size == 1 }.sortedDescending().map { height ->
        val best = groups.getValue(height).maxWith(ranking)
        if (height > 0) best.copy(resolutionLabel = "${height}p") else best
    }
    return copy(availableVideoFormats = formats, multiMediaList = multiMediaList.map { it.resolutionChoices(container) })
}

internal fun VideoMetadata.canDownloadImmediately(mode: com.omni.downloader.data.model.DownloadType): Boolean =
    multiMediaList.size <= 1 && mode != com.omni.downloader.data.model.DownloadType.AUDIO_ONLY &&
        (multiMediaList.firstOrNull() ?: this).availableVideoFormats.size <= 1
