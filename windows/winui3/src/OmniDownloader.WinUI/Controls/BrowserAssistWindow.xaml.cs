using System.Text.Json;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using Microsoft.Web.WebView2.Core;
using OmniDownloader.WinUI.Core.Models;
using OmniDownloader.WinUI.Helpers;
using OmniDownloader.WinUI.Services;
using Windows.System;
using WinRT.Interop;

namespace OmniDownloader.WinUI.Controls;

/// <summary>
/// WinUI 3 原生内置 WebView2 辅助浏览提取窗口：
/// 当连接到无 pywebview 壳子的纯服务端模式时，提供本地网页验证播放与媒体 DOM 读取能力。
/// </summary>
public sealed partial class BrowserAssistWindow : Window
{
    private readonly AppServices _services;
    private readonly Microsoft.UI.Dispatching.DispatcherQueue _dispatcher;
    private string _initialUrl;
    private bool _isClosed;
    private bool? _isNarrowToolbar;
    private CoreWebView2? _boundCore;
    private readonly Dictionary<string, BrowserAssistCandidate> _networkMedia = new(StringComparer.Ordinal);
    private bool _readingVideo;

    public BrowserAssistWindow(AppServices services, string initialUrl)
    {
        _services = services;
        _initialUrl = NormalizeUrl(initialUrl);
        InitializeComponent();
        _dispatcher = DispatcherQueue;

        _services.RegisterSecondaryWindow(this);
        Closed += BrowserAssistWindow_Closed;
        Title = $"OmniDownloader · {_services.Loc.T("内置浏览器辅助提取")}";
        _services.Loc.LanguageChanged += OnLanguageChanged;

        var icoPath = Path.Combine(AppContext.BaseDirectory, "Assets", "app.ico");
        if (File.Exists(icoPath)) AppWindow.SetIcon(icoPath);
        AppWindow.Resize(new Windows.Graphics.SizeInt32(1060, 780));
        NativeShellHelper.AttachAntiFlickerGuard(WindowNative.GetWindowHandle(this));
        ApplyTheme();

        RootGrid.ActualThemeChanged += RootGrid_ActualThemeChanged;
        _services.MainVm.ThemeAppearanceChanged += OnThemeChanged;

        AddressBox.Text = _initialUrl;
        _ = InitWebViewAsync();
    }

    private void RootGrid_ActualThemeChanged(FrameworkElement sender, object args)
    {
        if (!_isClosed && ThemeAppearanceLogic.ShouldReapplyOnActualThemeChanged(_services.LocalState.Current.Theme))
        {
            ApplyTheme();
        }
    }

    private void OnThemeChanged(object? sender, (string Theme, bool PureBlack) e)
    {
        try
        {
            if (_dispatcher.HasThreadAccess) ApplyTheme();
            else _dispatcher.TryEnqueue(ApplyTheme);
        }
        catch
        {
        }
    }

    private void ApplyTheme()
    {
        if (_isClosed || NativeShellHelper.IsApplyingThemeRefresh) return;
        var state = _services.LocalState.Current;
#if PERFORMANCE_PROBE
        var backdropStyle = state.BackdropStyle;
#else
        var backdropStyle = BackdropStyleLogic.NormalizeVisibleStyle(state.BackdropStyle);
#endif
        NativeShellHelper.ApplyThemeAndTitleBarColors(this, state.Theme, state.UsePureBlackDarkMode, state.AccentColor, backdropStyle, enableBackdrop: true);
    }

    private void RootGrid_SizeChanged(object sender, SizeChangedEventArgs e)
    {
        var narrow = e.NewSize.Width < 760;
        if (_isNarrowToolbar == narrow) return;
        _isNarrowToolbar = narrow;
        Grid.SetRow(ToolbarActionsPanel, narrow ? 1 : 0);
        Grid.SetColumn(ToolbarActionsPanel, narrow ? 0 : 2);
        Grid.SetColumnSpan(ToolbarActionsPanel, narrow ? 3 : 1);
        ToolbarActionsPanel.HorizontalAlignment = narrow ? HorizontalAlignment.Left : HorizontalAlignment.Right;
    }

    private void OnLanguageChanged(object? sender, string e)
    {
        try
        {
            if (_dispatcher.HasThreadAccess) Title = $"OmniDownloader · {_services.Loc.T("内置浏览器辅助提取")}";
            else _dispatcher.TryEnqueue(() => { if (!_isClosed) Title = $"OmniDownloader · {_services.Loc.T("内置浏览器辅助提取")}"; });
        }
        catch { }
    }

    private void BrowserAssistWindow_Closed(object sender, WindowEventArgs args)
    {
        _isClosed = true;
        Closed -= BrowserAssistWindow_Closed;
        RootGrid.ActualThemeChanged -= RootGrid_ActualThemeChanged;
        _services.Loc.LanguageChanged -= OnLanguageChanged;
        _services.MainVm.ThemeAppearanceChanged -= OnThemeChanged;
        AssistWebView.NavigationCompleted -= AssistWebView_NavigationCompleted;
        if (_boundCore is { } core)
        {
            try
            {
                core.DownloadStarting -= Core_DownloadStarting;
                core.NavigationStarting -= Core_NavigationStarting;
                core.WebResourceResponseReceived -= Core_WebResourceResponseReceived;
            }
            catch { }
            _boundCore = null;
        }
        try { AssistWebView.Close(); } catch { }
    }

    private void Core_DownloadStarting(Microsoft.Web.WebView2.Core.CoreWebView2 coreSender, Microsoft.Web.WebView2.Core.CoreWebView2DownloadStartingEventArgs dlArgs)
    {
        if (_isClosed) return;
        // 客户端内置浏览器严禁落入 Edge 浏览器默认下载记录，全部拦截转由本地任务引擎直存
        dlArgs.Cancel = true;
        dlArgs.Handled = true;
        var dlUri = dlArgs.DownloadOperation?.Uri;
        if (!string.IsNullOrWhiteSpace(dlUri) &&
            Uri.TryCreate(dlUri, UriKind.Absolute, out var parsed) &&
            (parsed.Scheme == Uri.UriSchemeHttp || parsed.Scheme == Uri.UriSchemeHttps))
        {
            var candidate = new BrowserAssistCandidate
            {
                Url = dlUri,
                Title = Path.GetFileNameWithoutExtension(dlArgs.ResultFilePath ?? string.Empty),
                SourcePage = coreSender.Source ?? AssistWebView.Source?.ToString() ?? string.Empty
            };
            _dispatcher.TryEnqueue(() =>
            {
                if (!_isClosed)
                {
                    _ = _services.MainVm.HomeVm.ConfirmAndDownloadAssistVideoAsync(candidate);
                }
            });
        }
    }

    private void Core_NavigationStarting(CoreWebView2 sender, CoreWebView2NavigationStartingEventArgs args)
    {
        _networkMedia.Clear();
        if (!IsHttpUrl(args.Uri)) args.Cancel = true;
    }

    private static bool IsHttpUrl(string value) =>
        Uri.TryCreate(value, UriKind.Absolute, out var uri) &&
        uri.Scheme is "http" or "https" && string.IsNullOrEmpty(uri.UserInfo);

    private void Core_WebResourceResponseReceived(CoreWebView2 sender, CoreWebView2WebResourceResponseReceivedEventArgs args)
    {
        if (_isClosed || !IsHttpUrl(sender.Source) || args.Response.StatusCode is not (200 or 206)) return;
        var url = args.Request.Uri;
        if (!IsHttpUrl(url) || url.Length > 8192 || _networkMedia.ContainsKey(url) || _networkMedia.Count >= 30) return;
        var responseHeaders = args.Response.Headers;
        if (!responseHeaders.Contains("Content-Type")) return;
        var contentType = responseHeaders.GetHeader("Content-Type").Split(';', 2)[0].Trim().ToLowerInvariant();
        var path = new Uri(url).AbsolutePath;
        var manifest = contentType is "application/vnd.apple.mpegurl" or "application/x-mpegurl"
            or "audio/mpegurl" or "audio/x-mpegurl" or "application/dash+xml";
        if (!manifest && (contentType is "application/octet-stream" or "text/plain"))
        {
            if (path.EndsWith(".m3u8", StringComparison.OrdinalIgnoreCase)) contentType = "application/vnd.apple.mpegurl";
            else if (path.EndsWith(".mpd", StringComparison.OrdinalIgnoreCase)) contentType = "application/dash+xml";
            manifest = contentType is "application/vnd.apple.mpegurl" or "application/dash+xml";
        }
        var requestHeaders = args.Request.Headers;
        var videoFile = (contentType is "video/mp4" or "video/webm" or "video/quicktime" or "video/ogg")
            && requestHeaders.Contains("Sec-Fetch-Dest") && requestHeaders.GetHeader("Sec-Fetch-Dest") == "video";
        if (!manifest && !videoFile) return;
        var referer = requestHeaders.Contains("Referer") ? requestHeaders.GetHeader("Referer") : string.Empty;
        _networkMedia[url] = new BrowserAssistCandidate
        {
            Url = url,
            ContentType = contentType,
            Referer = IsHttpUrl(referer) ? referer : string.Empty,
            SourcePage = sender.Source,
            Title = sender.DocumentTitle
        };
    }

    private void AssistWebView_NavigationCompleted(WebView2 sender, Microsoft.Web.WebView2.Core.CoreWebView2NavigationCompletedEventArgs args)
    {
        if (!_isClosed)
        {
            AddressBox.Text = AssistWebView.Source?.ToString() ?? _initialUrl;
        }
    }

    private static string NormalizeUrl(string raw)
    {
        var trimmed = (raw ?? string.Empty).Trim();
        if (string.IsNullOrEmpty(trimmed)) return "https://www.douyin.com";
        if (!trimmed.StartsWith("http://", StringComparison.OrdinalIgnoreCase) &&
            !trimmed.StartsWith("https://", StringComparison.OrdinalIgnoreCase))
        {
            return "https://" + trimmed;
        }
        return trimmed;
    }

    private async Task InitWebViewAsync()
    {
        try
        {
            await WebViewEnvironmentHelper.EnsureInitializedAsync(AssistWebView, _services);
            if (_isClosed || AssistWebView.CoreWebView2 is null) return;
            _boundCore = AssistWebView.CoreWebView2;
            _boundCore.DownloadStarting += Core_DownloadStarting;
            _boundCore.NavigationStarting += Core_NavigationStarting;
            _boundCore.WebResourceResponseReceived += Core_WebResourceResponseReceived;
            AssistWebView.NavigationCompleted += AssistWebView_NavigationCompleted;
            AssistWebView.Source = new Uri(_initialUrl);
        }
        catch (Exception ex)
        {
            if (!_isClosed)
            {
                AssistStatusBar.Severity = InfoBarSeverity.Error;
                AssistStatusBar.Message = _services.Loc.T("初始化 WebView2 运行时失败，请确认本机已安装 Microsoft Edge WebView2：%s", ex.Message);
            }
        }
    }

    private void NavigateAddress()
    {
        var url = NormalizeUrl(AddressBox.Text);
        if (Uri.TryCreate(url, UriKind.Absolute, out var uri))
        {
            AssistWebView.Source = uri;
        }
    }

    private void AddressBox_KeyDown(object sender, KeyRoutedEventArgs e)
    {
        if (e.Key == VirtualKey.Enter)
        {
            NavigateAddress();
            e.Handled = true;
        }
    }

    private void GoBtn_Click(object sender, RoutedEventArgs e) => NavigateAddress();

    private void ReloadBtn_Click(object sender, RoutedEventArgs e) => AssistWebView.Reload();

    private async void CaptureVideoBtn_Click(object sender, RoutedEventArgs e)
    {
        if (_readingVideo || _boundCore is not { } core) return;
        _readingVideo = true;
        try
        {
            var sourcePage = core.Source;
            const string js = """
                (() => {
                  const videos = Array.from(document.querySelectorAll('video'));
                  const candidates = [];
                  function add(raw, type, title, video) {
                    if (typeof raw !== 'string' || !raw.trim() || candidates.length >= 30) return false;
                    let url;
                    try { url = new URL(raw, document.baseURI); } catch { return false; }
                    if (!/^https?:$/.test(url.protocol) || url.username || url.password || url.href.length > 8192) return false;
                    url.hash = '';
                    const ext = url.pathname.split('.').pop().toLowerCase();
                    const mime = String(type || '').split(';')[0].trim().toLowerCase();
                    const types = {m3u8:'application/vnd.apple.mpegurl', mpd:'application/dash+xml',
                                   mp4:'video/mp4', webm:'video/webm', mov:'video/quicktime', ogv:'video/ogg'};
                    let content = Object.hasOwn(types, ext) ? types[ext] : '';
                    if (mime === 'hls') content = types.m3u8;
                    else if (mime === 'dash') content = types.mpd;
                    else if (Object.values(types).includes(mime) || mime === 'application/x-mpegurl') content = mime;
                    if (!content && !video?.played.length) return false;
                    candidates.push({url: url.href, ContentType: content, title: (title || document.title).slice(0,200),
                                     width: video?.videoWidth || 0, height: video?.videoHeight || 0});
                    return true;
                  }
                  for (const v of videos) {
                    add(v.currentSrc, v.type, '', v);
                    for (const node of [v, ...v.querySelectorAll('source')]) {
                      add(node.getAttribute('src') || node.dataset.src || node.dataset.videoSrc,
                          node.getAttribute('type'), '', v);
                    }
                  }
                  for (const node of document.querySelectorAll('[data-config]')) {
                    const raw = node.dataset.config;
                    if (!raw || raw.length > 131072) continue;
                    let cfg;
                    try { cfg = JSON.parse(raw); } catch { continue; }
                    if (!cfg || cfg.drm) continue;
                    for (const source of [cfg.video, cfg.video_h265]) {
                      if (source && !source.drm && add(source.url, source.type, node.dataset.video_title)) break;
                    }
                  }
                  return JSON.stringify({protected: videos.some(v => v.mediaKeys), candidates});
                })()
                """;
            var rawJson = await AssistWebView.ExecuteScriptAsync(js);
            if (_isClosed || sourcePage != core.Source) return;
            var innerJson = JsonSerializer.Deserialize<string>(rawJson);
            using var capture = JsonDocument.Parse(innerJson ?? "{}");
            var payload = capture.RootElement;
            var items = new List<BrowserAssistCandidate>();
            if (!payload.TryGetProperty("protected", out var protection) || !protection.GetBoolean())
            {
                var domItems = payload.TryGetProperty("candidates", out var nodes)
                    ? nodes.Deserialize<List<BrowserAssistCandidate>>() ?? new() : new();
                foreach (var item in domItems.Where(item => item.Url.Length <= 8192 && IsHttpUrl(item.Url)))
                {
                    var url = item.Url.Split('#', 2)[0];
                    item.Referer = string.Empty;
                    if (_networkMedia.TryGetValue(url, out var network) && network.SourcePage == sourcePage)
                    {
                        item.ContentType = network.ContentType;
                        item.Referer = network.Referer;
                    }
                    else if (IsHttpUrl(sourcePage))
                    {
                        var page = new Uri(sourcePage);
                        var media = new Uri(url);
                        if (page.Scheme != "https" || media.Scheme == "https")
                            item.Referer = page.GetLeftPart(UriPartial.Authority) == media.GetLeftPart(UriPartial.Authority)
                                ? sourcePage.Split('#', 2)[0] : page.GetLeftPart(UriPartial.Authority) + "/";
                    }
                    items.Add(item);
                }
                items.AddRange(_networkMedia.Values.Where(item => item.SourcePage == sourcePage));
                items = items.DistinctBy(item => item.Url.Split('#', 2)[0]).ToList();
            }
            if (items.Count == 0)
            {
                AssistStatusBar.Severity = InfoBarSeverity.Warning;
                AssistStatusBar.Message = _services.Loc.T("尚未发现可下载的视频源，请播放目标视频后重试。");
                return;
            }

            var candidate = items.Count == 1 ? items[0] : await SelectVideoAsync(items);
            if (_isClosed || sourcePage != core.Source || candidate is null) return;
            AssistStatusBar.Severity = InfoBarSeverity.Success;
            AssistStatusBar.Message = _services.Loc.T("已读取播放源，请在主窗口确认加入下载队列。");
            await _services.MainVm.HomeVm.ConfirmAndDownloadAssistVideoAsync(candidate);
        }
        catch (Exception ex)
        {
            if (_isClosed) return;
            AssistStatusBar.Severity = InfoBarSeverity.Error;
            AssistStatusBar.Message = _services.Loc.T("读取页面视频失败: %s", ex.Message);
        }
        finally
        {
            _readingVideo = false;
        }
    }

    private async Task<BrowserAssistCandidate?> SelectVideoAsync(List<BrowserAssistCandidate> items)
    {
        var choices = new ComboBox { HorizontalAlignment = HorizontalAlignment.Stretch };
        foreach (var item in items)
        {
            var address = new Uri(item.Url);
            var file = Path.GetFileName(address.AbsolutePath);
            var kind = item.ContentType.Contains("mpegurl") ? "HLS" : item.ContentType.Contains("dash+xml") ? "DASH" : "HTTP";
            choices.Items.Add($"{choices.Items.Count + 1}. {kind} · {address.Host}/{file}");
        }
        choices.SelectedIndex = 0;
        var dialog = new ContentDialog
        {
            XamlRoot = RootGrid.XamlRoot,
            Title = _services.Loc.T("保存网页视频"),
            Content = choices,
            PrimaryButtonText = _services.Loc.T("确定"),
            CloseButtonText = _services.Loc.T("取消"),
            DefaultButton = ContentDialogButton.Primary
        };
        return await dialog.ShowAsync() == ContentDialogResult.Primary ? items[choices.SelectedIndex] : null;
    }

    private async void CaptureImagesBtn_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            const string js = """
                JSON.stringify({
                  title: document.title || '网页图文捕获',
                  url: location.href,
                  images: Array.from(document.querySelectorAll('img'))
                    .map((img, i) => ({
                      id: 'web_' + i,
                      url: img.currentSrc || img.src || '',
                      width: img.naturalWidth || 0,
                      height: img.naturalHeight || 0
                    }))
                    .filter(x => /^https?:/i.test(x.url) && x.width >= 320 && x.height >= 320)
                    .filter((x, idx, arr) => arr.findIndex(y => y.url === x.url) === idx)
                    .slice(0, 60)
                })
                """;

            var rawJson = await AssistWebView.ExecuteScriptAsync(js);
            var innerJson = JsonSerializer.Deserialize<string>(rawJson) ?? "{}";
            using var doc = JsonDocument.Parse(innerJson);
            var root = doc.RootElement;
            var imgs = root.GetProperty("images");

            if (imgs.GetArrayLength() == 0)
            {
                AssistStatusBar.Severity = InfoBarSeverity.Warning;
                AssistStatusBar.Message = _services.Loc.T("当前页面未检测到尺寸不小于 320×320 的公开 HTTPS 图片。");
                return;
            }

            var post = new ImagePost
            {
                Platform = _services.Loc.T("网页捕获"),
                Title = root.GetProperty("title").GetString() ?? _services.Loc.T("网页图文"),
                Url = root.GetProperty("url").GetString() ?? string.Empty,
                Route = "winui_webview2"
            };
            foreach (var el in imgs.EnumerateArray())
            {
                var u = el.GetProperty("url").GetString() ?? string.Empty;
                post.Resources.Add(new ImageResource
                {
                    Id = el.GetProperty("id").GetString() ?? Guid.NewGuid().ToString("N"),
                    Url = u,
                    PreviewUrl = u,
                    Width = el.GetProperty("width").GetInt32(),
                    Height = el.GetProperty("height").GetInt32(),
                    Kind = "IMAGE",
                    Original = true
                });
            }

            _services.MainVm.RunOnUi(() =>
            {
                _services.MainVm.HomeVm.LoadImagePost(post);
                _services.MainVm.Notify("已从网页提取 %d 张图片", InfoBarSeverity.Success, post.Resources.Count);
            });
            Close();
        }
        catch (Exception ex)
        {
            AssistStatusBar.Severity = InfoBarSeverity.Error;
            AssistStatusBar.Message = _services.Loc.T("提取页面图文失败: %s", ex.Message);
        }
    }
}
