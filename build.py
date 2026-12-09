# -*- coding: utf-8 -*-
"""
打包脚本：把 RTSP Pusher 打成免安装的 exe 目录。

产物结构（dist/RTSPPusher/）：
    RTSPPusher.exe          ← 双击运行
    ffmpeg/ffmpeg.exe       ← 推流核心
    ffmpeg/ffprobe.exe      ← 媒体探测
    ffmpeg/ffplay.exe       ← 本地预览
    mediamtx/mediamtx.exe   ← 内置 RTSP 服务器

用法：python build.py
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(ROOT, "dist")
BUILD = os.path.join(ROOT, "build")
APP_DIR = os.path.join(DIST, "RTSPPusher")

NEEDED = {
    "ffmpeg": ["ffmpeg.exe", "ffprobe.exe", "ffplay.exe"],
    "mediamtx": ["mediamtx.exe"],
}


def run(cmd, **kw):
    print(">", " ".join(cmd))
    r = subprocess.run(cmd, **kw)
    if r.returncode != 0:
        sys.exit(f"命令失败，退出码 {r.returncode}")
    return r


def main():
    for d in (DIST, BUILD):
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)

    print("\n== 1. PyInstaller 打包 ==")
    icon = os.path.join(ROOT, "docs", "app.ico")
    icon_args = ["--icon", icon] if os.path.isfile(icon) else []
    run([sys.executable, "-m", "PyInstaller",
         "--noconfirm", "--clean",
         "--name", "RTSPPusher",
         "--windowed",                       # 不弹控制台
         "--onedir",                         # 目录模式，启动快
         "--paths", os.path.join(ROOT, "app"),
         "--hidden-import", "core",
         "--hidden-import", "gui",
         "--distpath", DIST,
         "--workpath", BUILD,
         "--specpath", BUILD] + icon_args + [
         os.path.join(ROOT, "main.py")],
        cwd=ROOT)

    print("\n== 2. 拷贝外部二进制 ==")
    for sub, files in NEEDED.items():
        src_dir = os.path.join(ROOT, sub)
        dst_dir = os.path.join(APP_DIR, sub)
        os.makedirs(dst_dir, exist_ok=True)
        for f in files:
            src = os.path.join(src_dir, f)
            if not os.path.isfile(src):
                sys.exit(f"缺少 {src}")
            shutil.copy2(src, os.path.join(dst_dir, f))
            print(f"   {sub}/{f}  {os.path.getsize(src) / 1048576:.1f} MB")

    print("\n== 3. 写说明文件 + 图标 ==")
    with open(os.path.join(APP_DIR, "使用说明.txt"), "w", encoding="utf-8") as f:
        f.write(README)
    icon = os.path.join(ROOT, "docs", "app.ico")
    if os.path.isfile(icon):
        shutil.copy2(icon, os.path.join(APP_DIR, "app.ico"))
        print("   app.ico")

    print("\n== 4. 校验产物 ==")
    exe = os.path.join(APP_DIR, "RTSPPusher.exe")
    assert os.path.isfile(exe), "没生成 exe"
    total = 0
    for dirpath, _, names in os.walk(APP_DIR):
        for n in names:
            total += os.path.getsize(os.path.join(dirpath, n))
    print(f"   产物目录: {APP_DIR}")
    print(f"   总大小  : {total / 1048576:.1f} MB")
    print("\n完成 ✅")


README = """RTSP Pusher —— 纯 copy 推流工具
=====================================

【这是什么】
把本地视频文件推成 RTSP 流，不重新编码（-c:v copy），
并用 Annex-B 处理保证每个 IDR 关键帧都自带 SPS/PPS，
任何播放器从任意关键帧接入都不会花屏。

【怎么用】
1. 双击 RTSPPusher.exe
2. 「选择视频文件」→ 挑一个 mp4/mkv/ts/mov
3. 端口、流名称随便改（默认 8554 / mystream）
4. 点「开始推流」
5. 播放器打开 rtsp://本机IP:8554/mystream（本机用 rtsp://localhost:8554/mystream）

「开始推流」会自动把服务器拉起来（后台启动，不卡界面），不用先点「启动服务器」。
只点一次就够了 —— 默认勾着「循环播放」，播完自动从头再来，
断线（服务器重启/网络抖动）也会自己重连，界面显示「循环第 N 轮」。
要停就点「停止推流」。

VLC：媒体 → 打开网络串流 → 粘贴上面的地址

【目录结构】
RTSPPusher.exe          主程序
app.ico                 程序图标
ffmpeg/ffmpeg.exe       推流核心
ffmpeg/ffprobe.exe      媒体探测
ffmpeg/ffplay.exe       本地预览
mediamtx/mediamtx.exe   内置 RTSP 服务器

这四个 exe 必须和主程序放在一起，删了就用不了。
整个文件夹可以直接拷到 U 盘 / 别的电脑，免安装，双击 exe 就能跑。

【已验证】
· H.264 (AVC) / H.265 (HEVC) 视频 —— 纯 copy，不重编码
· AAC / MP3 / Opus 音频 —— 直接 copy
· AC3 / PCM 音频 —— RTSP 不支持，自动丢弃或转 AAC
· 循环推流 + 断线自动重连（2/4/8/15 秒退避）、指定起始时间、推第三方 RTSP 服务器
· 「验证 SPS/PPS」按钮：拉流 4 秒，实测确认每个 IDR 都带参数集

【注意】
· HEVC 推流能推，但 ffmpeg 系播放器拉流兼容性差，
  建议用 VLC 或海康/大华设备验证。
· 端口被占用时会提示换端口，程序不会去杀别的进程。
"""


if __name__ == "__main__":
    main()
