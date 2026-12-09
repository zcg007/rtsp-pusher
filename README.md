# RTSP Pusher 源码

把本地视频文件推成 RTSP 流的 Windows 桌面工具。**不重新转码**（`-c:v copy`），
并且保证每个 IDR 关键帧都自带 SPS/PPS。

## 为什么需要它

mp4 / mkv 里的 H.264、H.265 是**长度前缀**（AVCC / hvcC）格式，参数集（SPS/PPS）
只存在 extradata 里，ffmpeg 的 rtsp muxer 只把它们塞进 SDP 的
`sprop-parameter-sets`，**不会**给每个关键帧补参数集。

结果就是：播放器从流中间任意一个 IDR 接入时，前面没有 SPS/PPS，直接花屏或黑屏。

本工具加 `-bsf:v h264_mp4toannexb`（HEVC 用 `hevc_mp4toannexb`），把码流转成
带内参数集（in-band Annex-B），每个 IDR 前都跟着 SPS/PPS。实测抓 RTP 包：

| 源 | bsf | IDR 数 | 带参数集的 IDR |
|---|---|---|---|
| mp4 H.264 | 无 | 4 | **0 / 4** ❌ |
| mp4 H.264 | `h264_mp4toannexb` | 4 | **4 / 4** ✅ |
| mkv H.264 | 无 | 4 | **0 / 4** ❌ |
| mkv H.264 | `h264_mp4toannexb` | 4 | **4 / 4** ✅ |
| mp4 HEVC | `hevc_mp4toannexb` | 1 | **1 / 1** ✅ |
| ts H.264 | 无（ts 本来带内） | 4 | 4 / 4 ✅ |

## 功能

- 选择视频文件 → 自动探测编码/分辨率/帧率/时长/关键帧间隔
- 纯 copy 推流，视频零转码
- 内置 MediaMTX 服务器，**点开始推流时会自动拉起**（后台启动，不卡界面），实时显示在线拉流路数
- **循环推流 + 断线自动重连**：点一次「开始推流」就一直推，播完自动从头再来，
  服务器重启/网络抖动导致断开也会自己爬起来（指数退避 2→4→8→15 秒）
- 指定起始时间
- 音频自动适配：AAC/MP3/Opus 直接 copy，AC3/PCM 自动丢弃或转 AAC
- **「验证 SPS/PPS」按钮**：拉流 4 秒，真实扫描 NAL，告诉你每个 IDR 是否都带参数集
- 本地预览（ffplay）、复制地址、复制完整命令行

## 目录结构

```
main.py                 程序入口
app/core.py             核心逻辑（探测 / 推流 / 服务器 / NAL 分析）
app/gui.py              tkinter 界面
build.py                打包成 exe（PyInstaller）
pack_zip.py             打成免安装 zip
docs/app.ico            程序图标
docs/screenshot.png     界面截图
licenses/               第三方许可证
ffmpeg/                 放 ffmpeg 的 exe（需自行下载，见下）
mediamtx/               放 mediamtx.exe（需自行下载，见下）
```

## 准备依赖

本仓库**不含二进制文件**（体积太大），需要自己放进去：

### 1. FFmpeg

从 https://www.gyan.dev/ffmpeg/builds/ 下载 **essentials** 版，
解压后把这三个文件放进 `ffmpeg/`：

```
ffmpeg/ffmpeg.exe
ffmpeg/ffprobe.exe
ffmpeg/ffplay.exe
```

### 2. MediaMTX

从 https://github.com/bluenviron/mediamtx/releases 下载 Windows amd64 版，
把 `mediamtx.exe` 放进 `mediamtx/`：

```
mediamtx/mediamtx.exe
```

## 运行

```bash
python main.py
```

依赖：Python 3.9+、tkinter（标准库自带）。**不需要任何第三方 Python 包**。

## 打包

```bash
python build.py      # 产物在 dist/RTSPPusher/
python pack_zip.py   # 再压成 dist/RTSPPusher-1.0.0-portable.zip
```

打包需要 PyInstaller：`pip install pyinstaller`。

拿到 zip 的人解压后双击 `RTSPPusher.exe` 就能用，**不用安装、不写注册表**，
整个文件夹可以拷到 U 盘或别的电脑。设置存在 `%APPDATA%\RTSPPusher\settings.json`。

## 用法

1. 选视频文件
2. 设端口和流名称（默认 `8554` / `mystream`）
3. 点「开始推流」—— **服务器没启动的话会自动拉起来**，不用先点「启动服务器」
4. 播放器打开 `rtsp://本机IP:8554/mystream`（本机测试用 `rtsp://localhost:8554/mystream`）

要推给第三方 RTSP 服务器，直接把「推流地址」框里的地址改成对方的即可。

推流命令等价于：

```
ffmpeg -stream_loop -1 -re -i input.mp4 \
  -map 0:v:0 -c:v copy -bsf:v h264_mp4toannexb \
  -map 0:a:0 -c:a copy \
  -f rtsp -rtsp_transport tcp rtsp://localhost:8554/mystream
```

## 已知限制

- **HEVC over RTSP**：能推，但 ffmpeg 系播放器拉流兼容性差。请用 VLC 或海康/大华设备验证。
- 只处理单路视频 + 单路音频。
- 纯 copy 意味着源文件编码必须是 RTSP 能承载的格式（H.264/H.265）。
  其他编码（如 VP9/AV1）没有对应 annexb 滤镜，只能靠 SDP 传参数集。

## 许可证

本项目**自有代码**以 **MIT** 发布，全文见 [`LICENSE`](LICENSE)。

运行时依赖的第三方组件：

| 组件 | 版本 | 许可证 |
|---|---|---|
| FFmpeg | 8.1.1 gyan.dev essentials | **GPLv3** |
| MediaMTX | 1.15.1 | **MIT** |
| Python | 3.9+ | PSF |

**注意**：gyan.dev 的 essentials 构建开了 `--enable-gpl --enable-version3 --enable-libx264`，
所以 FFmpeg 二进制是 **GPLv3**。分发内含 ffmpeg.exe 的包时需附 GPLv3 全文并提供源码获取途径。

本项目自有代码与 FFmpeg 是**进程边界隔离**（`subprocess.Popen` 调用），
不构成衍生作品，因此自有代码可以用 MIT。两者可以共存。

许可证全文见 [`licenses/`](licenses/)：

- `licenses/ffmpeg-GPLv3.txt`
- `licenses/mediamtx-MIT.txt`
- `licenses/README.md`（详细合规说明）

想完全避开 GPL，把 `ffmpeg/` 换成 LGPL 构建也能跑 —— 本项目只用 `-c:v copy`
和 `-bsf:v h264_mp4toannexb`，不依赖任何 GPL 编码器。

## 技术备注

- `-bsf:v h264_mp4toannexb` 对已经是 Annex-B 的裸流（.h264/.h265）无害。
- 不要用 `dump_extra` bsf 代替：实测会让 rtsp muxer 的 DESCRIBE 失败。
- 音频 copy 支持面实测：aac / mp3 / opus 可以；ac3 / pcm 服务端直接 400。
- Windows 上检测端口占用**不能**用 `SO_REUSEADDR`，否则会把已被监听的端口误判为空闲。
- 端口占用检测必须走 **IPv6 双栈**（`AF_INET6` + `IPV6_V6ONLY=0`）：mediamtx 的 `:8554`
  实际绑的是 `[::]:8554`，只测 `0.0.0.0` 会漏判。
- 启动服务器后必须**再确认自己的进程还活着**：端口被别的程序占着时，`wait_port()`
  照样能连上（连的是别人），会假报"运行中"。
- **`start()` / `stop()` 必须用 `threading.RLock` 串行化**：GUI 的按钮都跑在后台线程里，
  用户连点两下就是并发调用。实测 6 线程并发 `Pusher.start()` 会起 **7 个 ffmpeg**，
  `stop()` 只收得掉 1 个，剩下 6 个变孤儿一直推流。
- **临时目录要手动兜底清理**：`tempfile.mkdtemp` 建了 `mtx_xxx` 后如果 `spawn()` 抛异常，
  必须 `shutil.rmtree` 掉。启动时再调 `cleanup_stale_tmp()` 清超过 1 小时的残留。
- **流名称要防路径穿越**：`normalize_path_name()` 逐段过滤 `.`/`..` 并限长 128。
- **共享地址要选对网卡**：多网卡/多 IP 时按「默认路由出口」排序，
  不能简单按私有网段字符串排序（`172.x` 会排到 `192.x` 前面）。
