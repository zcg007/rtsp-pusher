# 第三方组件与许可证

本项目的**自有代码**（`main.py`、`app/core.py`、`app/gui.py`、`build.py`、`pack_zip.py`）
以 **MIT** 许可证发布，全文见仓库根目录 [`LICENSE`](../LICENSE)。

但本工具是**对下面这些第三方程序的封装与调度**，运行时依赖它们的可执行文件。
分发本项目（尤其是分发免安装包）时，必须同时遵守这些组件的许可证。

---

## 1. FFmpeg —— GPLv3

| 项 | 值 |
|---|---|
| 组件 | `ffmpeg.exe` / `ffprobe.exe` / `ffplay.exe` |
| 本项目实测版本 | `ffmpeg 8.1.1-essentials_build-www.gyan.dev` |
| 构建来源 | https://www.gyan.dev/ffmpeg/builds/ |
| 许可证 | **GNU General Public License v3.0**（GPLv3） |
| 许可证全文 | [`ffmpeg-GPLv3.txt`](ffmpeg-GPLv3.txt) |
| 上游源码 | https://ffmpeg.org/download.html · https://git.ffmpeg.org/ffmpeg.git |

### 为什么是 GPLv3 而不是 LGPL

ffmpeg 默认以 LGPL 发布，但本工具使用的 gyan.dev `essentials` 构建带了这些开关：

```
--enable-gpl --enable-version3 --enable-libx264 --enable-libx265 --enable-libxvid
--enable-libaom --enable-libvidstab --enable-libvmaf --enable-libmp3lame ...
```

`--enable-gpl` 与 `--enable-libx264`（x264 本身是 GPL）把整个二进制拉进 GPL 范畴，
`--enable-version3` 进一步确定为 **GPLv3**（而非 GPLv2）。

### 对使用者的实际影响

- **可以**自由使用、复制、分发本工具，包括商业环境。
- **可以**修改本项目自有代码（MIT 部分无任何限制）。
- **必须**：分发本工具时一并提供 ffmpeg 的 GPLv3 许可证文本（本目录已含），
  并在被要求时提供 ffmpeg 的对应源码。**本项目不修改 ffmpeg**，
  因此指向官方源码地址即可满足。
- **注意**：如果你把本项目自有代码与 ffmpeg 静态链接（本项目**没有**这么做，
  只是以子进程方式调用 `ffmpeg.exe`），自有代码也会被 GPL 传染。
  当前架构是**进程分离调用**，MIT 与 GPLv3 可以共存。

> 如需完全避开 GPL，可自行把 `ffmpeg/` 换成 LGPL 构建
> （`--disable-gpl` 且不含 x264/x265 等 GPL 库）。本项目只用到 `-c:v copy`
> 和 `-bsf:v h264_mp4toannexb`，不依赖任何 GPL 编码器，**LGPL 构建同样能跑**。
> 唯一例外是「音频转 AAC」功能：LGPL 构建里没有 libx264 无妨，但原生 `aac`
> 编码器在 LGPL 构建中是可用的。

---

## 2. MediaMTX —— MIT

| 项 | 值 |
|---|---|
| 组件 | `mediamtx.exe` |
| 本项目实测版本 | `v1.15.1` |
| 上游仓库 | https://github.com/bluenviron/mediamtx |
| 许可证 | **MIT License** |
| 版权 | Copyright (c) 2019 aler9 |
| 许可证全文 | [`mediamtx-MIT.txt`](mediamtx-MIT.txt) |

MIT 要求：分发时保留版权声明与许可声明。本目录的 `mediamtx-MIT.txt` 即满足此要求。

---

## 3. Python 标准库与运行时

本项目自有代码只使用 **Python 标准库**（`tkinter`、`subprocess`、`socket`、`threading` 等），
无任何第三方 Python 依赖。

打包成 exe 时由 **PyInstaller** 生成，PyInstaller 本身是 **GPLv2 + 特殊例外条款**
（Bootloader Exception），该例外明确允许把打包产物以任意许可证分发，
**不会**让本项目变成 GPL。参见：
https://github.com/pyinstaller/pyinstaller/blob/develop/COPYING.txt

Python 解释器本身为 **PSF License**，允许自由分发。

---

## 4. 本项目自身的许可证选择说明

自有代码采用 **MIT** 而非 GPL，是因为：

- 自有代码与 GPL 组件是**进程边界隔离**的（`subprocess.Popen` 调用 `ffmpeg.exe`），
  不构成衍生作品；
- MIT 更便于他人复用其中的 GUI 骨架、ffmpeg 参数组装逻辑。

**但请注意**：如果你分发的是**免安装包**（内含 `ffmpeg.exe`），
整个分发包在事实上包含 GPLv3 组件，接收方对 ffmpeg 部分享有 GPLv3 权利。
这是分发行为本身的约束，与自有代码用 MIT 并不冲突。

---

## 5. 汇总表

| 组件 | 版本 | 许可证 | 分发义务 |
|---|---|---|---|
| RTSP Pusher 自有代码 | 1.0.0 | MIT | 保留版权与许可声明 |
| FFmpeg (gyan.dev essentials) | 8.1.1 | **GPLv3** | 附许可证全文 + 提供源码途径 |
| MediaMTX | 1.15.1 | MIT | 保留版权与许可声明 |
| Python | 3.9+ | PSF | 无实质限制 |
| PyInstaller | 打包工具 | GPLv2 + Bootloader Exception | 产物可任意许可分发 |
