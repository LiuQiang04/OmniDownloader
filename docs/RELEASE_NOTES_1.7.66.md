## 下载

| 版本 | 下载文件 | 启动方式 |
| --- | --- | --- |
| Windows 10 / 11 x64 桌面版 | [Windows 客户端](https://github.com/LiuQiang04/OmniDownloader/releases/download/v1.7.66/OmniDownloader-1.7.66-Windows-x64.zip) | 完整解压后运行 `OmniDownloader_WinUI.exe` |
| Windows x64 独立网页版 | [Windows 网页版](https://github.com/LiuQiang04/OmniDownloader/releases/download/v1.7.66/OmniDownloader_Web-1.7.66.zip) | 完整解压后运行 `OmniDownloader_Web.exe`，浏览器打开本机下载页 |
| Android 8.0 及以上 ARM64 | [Android 共存版 APK](https://github.com/LiuQiang04/OmniDownloader/releases/download/v1.7.66/OmniDownloader-1.7.66-arm64-v8a-coexist.apk) | 安装后打开 OmniDownloader Web |

Windows 两个版本共享正式版的本机设置和下载记录。等现有任务完成后从托盘退出旧版，解压到新目录再启动。旧视频号试用包使用独立目录，首次使用正式版可能要重新登录。

Android 共存版沿用 1.7.63 Web 的包名和测试签名，可覆盖该共存版并与原版并存。此 APK 为测试签名，未在安卓真机实测。

## 下载页

- 下载模式和封装容器移到下载设置。网页版点顶部齿轮，Windows 客户端和 Android 在设置里打开下载选项。
- 单个普通视频只有一种清晰度时，解析成功直接加入下载队列。同一分辨率的 H.264、HEVC 等编码会合并。存在多个分辨率时可选 1080p、720p 等。
- 合集、图文和纯音频导出仍保留选择步骤。Android 补回普通网页播放器配置解析和内置浏览器的「读取页面视频」入口。

## 微信视频号（实验性）

复制普通视频的分享链接（例如 `https://weixin.qq.com/sph/…`），粘贴到首页解析。

- Windows 客户端在「设置 → 账号」选择「微信视频号（腾讯元宝）」登录，网页版也可从登录提示进入。确认独立 Edge 窗口已登录后，回到应用保存会话。
- Android 解析时会打开应用内的腾讯元宝页面。如果需要登录，完成后点「登录完成，继续解析」。
- 解析会把去除跟踪参数的分享链接发送给腾讯元宝，再从微信网页预览获取视频。下载请求不会携带元宝账号凭据。
- 仅支持微信网页预览提供可播放视频的作品。图集和直播暂不支持，临时播放地址过期时请重新解析。请仅下载有权保存的内容。
