using OmniDownloader.WinUI.Core.Models;
using Xunit;

public sealed class ImmediateDownloadTests
{
    [Fact]
    public void SingleResolutionUsesSavedSettingsAndStreamId()
    {
        var video = new VideoMetadata { Url = "https://example.org/a", DefaultContainer = "mkv", DefaultDownloadType = "VIDEO_ONLY" };
        video.AvailableVideoFormats.Add(new FormatOption { FormatId = "id42", Height = 1080 });
        var item = OmniDomainLogic.TryBuildImmediateDownload(video);
        Assert.NotNull(item);
        Assert.Equal("VIDEO_ONLY", item.DownloadType);
        Assert.Equal("mkv", item.QualitySelection?.Container);
        Assert.Equal("id42", item.SelectedVideoFormatId);
    }

    [Fact]
    public void ChoicesAndCollectionsWaitForConfirmation()
    {
        var video = new VideoMetadata { DefaultDownloadType = "AUDIO_ONLY" };
        Assert.Null(OmniDomainLogic.TryBuildImmediateDownload(video));
        video.DefaultDownloadType = "VIDEO_WITH_AUDIO";
        video.MultiMediaList.Add(new VideoMetadata());
        video.MultiMediaList.Add(new VideoMetadata());
        Assert.Null(OmniDomainLogic.TryBuildImmediateDownload(video));
        video.MultiMediaList.Clear();
        video.AvailableVideoFormats.Add(new FormatOption { Height = 720 });
        video.AvailableVideoFormats.Add(new FormatOption { Height = 1080 });
        Assert.Null(OmniDomainLogic.TryBuildImmediateDownload(video));
    }
}
