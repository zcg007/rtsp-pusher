# -*- coding: utf-8 -*-
"""
RTSP Pusher 核心层
==================
职责：
  1. 定位 ffmpeg / ffprobe / ffplay / mediamtx
  2. 用 ffprobe 探测媒体信息
  3. 生成 mediamtx 配置并管理其进程
  4. 组装「纯 copy + 带 SPS/PPS 的 IDR」推流命令并管理 ffmpeg 进程
  5. 推流后验证：拉流 4 秒，扫描 NAL，确认每个 IDR 前面都跟着 SPS/PPS

关键点（已实测验证）：
  mp4/mkv 里的 H.264/H.265 是「长度前缀」(AVCC/hvcC) 格式，参数集放在
  extradata 里，只在 SDP 的 sprop-parameter-sets 出现一次。ffmpeg 的 rtsp
  muxer 会把包转成 RTP 负载，但**不会**给每个 IDR 补 SPS/PPS。
  加 -bsf:v h264_mp4toannexb / hevc_mp4toannexb 后，参数集变成带内
  (in-band) Annex-B，每个 IDR 前都带 SPS/PPS，任何播放器都能从关键帧
  直接解码。
"""
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

APP_NAME = "RTSP Pusher"
APP_VERSION = "1.0.0"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# --------------------------------------------------------------------------
# 孤儿进程防护（Windows Job Object）
# --------------------------------------------------------------------------
# 父进程被强杀 / 崩溃时，它拉起的 ffmpeg、mediamtx 会变成孤儿进程继续占着
# 8554、8000 端口，用户下次启动直接报「端口被占用」，任务管理器里还得手动清。
# Windows 的正解是把子进程挂进一个设了 KILL_ON_JOB_CLOSE 的 Job：
# Job 句柄是进程私有的，父进程一死内核就关句柄，Job 里所有进程跟着被杀。
_JOB_HANDLE = None


def _ensure_job():
    """创建（或复用）本进程的 Job Object，失败时返回 None 并静默降级。"""
    global _JOB_HANDLE
    if os.name != "nt":
        return None
    if _JOB_HANDLE is not None:
        return _JOB_HANDLE
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
                ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [("ReadOperationCount", ctypes.c_ulonglong),
                        ("WriteOperationCount", ctypes.c_ulonglong),
                        ("OtherOperationCount", ctypes.c_ulonglong),
                        ("ReadTransferCount", ctypes.c_ulonglong),
                        ("WriteTransferCount", ctypes.c_ulonglong),
                        ("OtherTransferCount", ctypes.c_ulonglong)]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
        JobObjectExtendedLimitInformation = 9

        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            return None
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            handle, JobObjectExtendedLimitInformation,
            ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            kernel32.CloseHandle(handle)
            return None
        _JOB_HANDLE = handle
        return handle
    except Exception:          # noqa: BLE001 - 拿不到 Job 只是少了保险，不该拦程序
        return None


def assign_to_job(proc):
    """把子进程挂进 Job（父进程一死就跟着死）。失败静默忽略。"""
    if os.name != "nt" or proc is None:
        return False
    job = _ensure_job()
    if not job:
        return False
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = int(proc._handle)          # Popen 内部的 Win32 进程句柄
        return bool(kernel32.AssignProcessToJobObject(job, handle))
    except Exception:          # noqa: BLE001
        return False


def spawn(args, **kwargs):
    """
    统一的子进程启动入口：带上 CREATE_NO_WINDOW，并挂进 Job Object。
    所有外部程序（ffmpeg / ffprobe / ffplay / mediamtx）都必须走这里。
    """
    kwargs.setdefault("creationflags", CREATE_NO_WINDOW)
    proc = subprocess.Popen(args, **kwargs)
    assign_to_job(proc)
    return proc

VIDEO_BSF = {
    "h264": "h264_mp4toannexb",
    "hevc": "hevc_mp4toannexb",
}
# RTSP muxer 支持直接 copy 的音频编码（实测 aac/mp3/opus 可以，ac3/pcm 被拒）
RTSP_AUDIO_OK = {"aac", "mp3", "opus"}
AUDIO_DISPLAY = {
    "aac": "AAC", "mp3": "MP3", "opus": "Opus", "ac3": "AC3", "eac3": "EAC3",
    "pcm_s16le": "PCM", "pcm_s16be": "PCM", "pcm_f32le": "PCM", "flac": "FLAC",
    "vorbis": "Vorbis", "mp2": "MP2", "alac": "ALAC", "dts": "DTS",
}


# --------------------------------------------------------------------------
# 路径定位
# --------------------------------------------------------------------------
def app_root() -> str:
    """程序根目录：打包后在 exe 同级，开发时在项目根。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def bundle_dir() -> str:
    """
    随程序打包进去的资源目录。
    单文件 exe 运行时 PyInstaller 会解压到 sys._MEIPASS（临时目录），
    目录模式则是 exe 同级；开发时是项目根。
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return meipass
    return app_root()


def _writable(d: str) -> bool:
    """试着在目录里写个文件，判断能不能用。"""
    try:
        os.makedirs(d, exist_ok=True)
        probe = os.path.join(d, ".probe")
        with open(probe, "wb") as f:
            f.write(b"0")
        os.remove(probe)
        return True
    except OSError:
        return False


def work_dir() -> str:
    """
    程序自己的临时目录。
    不用系统 TEMP：本机 %TEMP% 与 D:\\temp 对 ffmpeg 都是 Permission denied。
    优先 <程序目录>\\.tmp；程序目录不可写（比如放在 Program Files）时
    退到 %LOCALAPPDATA%\\RTSPPusher\\.tmp。
    """
    d = os.path.join(app_root(), ".tmp")
    if _writable(d):
        return d
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    d = os.path.join(base, "RTSPPusher", ".tmp")
    os.makedirs(d, exist_ok=True)
    return d


def _fallback_paths(name: str):
    """本机已知的可用二进制（项目目录缺失时的兜底）。"""
    return {
        "ffmpeg": [
            r"D:\temp\ffmpeg\ffmpeg-8.1.1-essentials_build\bin\ffmpeg.exe",
            r"D:\Program Files (x86)\jtl\ffmpeg\ffmpeg.exe",
            r"D:\jetson-tools-admin_v1_2_19\ffmpeg\ffmpeg.exe",
        ],
        "ffprobe": [
            r"D:\temp\ffmpeg\ffmpeg-8.1.1-essentials_build\bin\ffprobe.exe",
            r"D:\ffmpeg-20181028-e95987f-win32-static\ffmpeg-20181028-e95987f-win32-static\bin\ffprobe.exe",
        ],
        "ffplay": [
            r"D:\temp\ffmpeg\ffmpeg-8.1.1-essentials_build\bin\ffplay.exe",
        ],
        "mediamtx": [
            r"D:\mediamtx_v1.15.1_windows_amd64\mediamtx.exe",
        ],
    }.get(name, [])


def find_binary(name: str):
    """按优先级找可执行文件：打包资源目录 → 程序目录 → PATH → 本机兜底路径。"""
    exe = name + ".exe" if os.name == "nt" else name
    root = app_root()
    bun = bundle_dir()
    sub = "mediamtx" if name == "mediamtx" else "ffmpeg"
    cands = [
        os.path.join(bun, sub, exe),          # 单文件解压目录 / 目录模式 exe 同级
        os.path.join(bun, exe),
        os.path.join(root, sub, exe),         # 用户手动丢在 exe 旁边也能用
        os.path.join(root, exe),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), exe),
    ]
    w = shutil.which(name)
    if w:
        cands.append(w)
    cands.extend(_fallback_paths(name))
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def binaries() -> dict:
    return {k: find_binary(k) for k in ("ffmpeg", "ffprobe", "ffplay", "mediamtx")}


# --------------------------------------------------------------------------
# 工具函数
# --------------------------------------------------------------------------
def decode_bytes(b: bytes) -> str:
    """ffmpeg/mediamtx 输出解码：优先 UTF-8，失败回退 GBK。"""
    if not b:
        return ""
    for enc in ("utf-8", "gbk"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")


def fmt_size(n) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return "-"


def fmt_bitrate(bps) -> str:
    try:
        bps = float(bps)
    except (TypeError, ValueError):
        return "-"
    if bps <= 0:
        return "-"
    if bps >= 1_000_000:
        return f"{bps / 1_000_000:.2f} Mbps"
    return f"{bps / 1000:.0f} kbps"


def fmt_duration(sec) -> str:
    try:
        sec = float(sec)
    except (TypeError, ValueError):
        return "-"
    if sec <= 0 or sec != sec:
        return "-"
    h = int(sec // 3600)
    m = int(sec % 3600 // 60)
    s = sec % 60
    return f"{h:d}:{m:02d}:{s:05.2f}" if h else f"{m:d}:{s:05.2f}"


def parse_timecode(text: str):
    """'01:02:03' / '62' / '00:01:02.500' → 秒。空串返回 None。"""
    text = (text or "").strip()
    if not text:
        return None
    try:
        parts = [float(p) for p in text.split(":")]
    except ValueError:
        return None
    total = 0.0
    for p in parts:
        total = total * 60 + p
    return total if total >= 0 else None


# RTSP 路径只接受 URL 里的安全字符。
# 实测（mediamtx v1.15.1 + ffmpeg 8.x）：
#   'mystream' 'my-stream' 'my_stream' 'my.stream' 'UPPER' 'a/b'  → 正常
#   '我的流' 'test@1'                                            → 400 Bad Request
#   'my stream'                                                  → 连接直接断
# 百分号编码也救不了（ffmpeg 会再编码一次），只能从源头挡掉。
_PATH_NAME_BAD = re.compile(r"[^A-Za-z0-9._\-/]")
# 纯点号（. / ..）在 URL 里会被规范化成上级路径，必须挡掉
_PATH_NAME_DOTS = re.compile(r"^[./]+$")


def normalize_path_name(name: str) -> str:
    """
    把流名称清洗成 RTSP 路径安全的形式。

    中文/空格/@ 等字符 mediamtx 会直接 400（实测），百分号编码也没用
    （ffmpeg 会二次编码），所以只能在源头替换掉。

    另外必须干掉 "." 和 ".." 段：RTSP 客户端/服务端会做路径规范化，
    用户填 "../../etc/passwd" 时显示的地址和实际注册的流名可能不一致，
    排查起来极其费劲。结果为空或全是点号时回退 mystream。

    长度上限 128：RTSP 路径过长时有些播放器直接拒绝，而且 mediamtx
    的日志和界面都会被撑爆。
    """
    name = (name or "").strip().strip("/")
    if _PATH_NAME_DOTS.match(name or ""):
        return "mystream"
    name = _PATH_NAME_BAD.sub("_", name)
    name = re.sub(r"_{2,}", "_", name).strip("_/")
    # 逐段过滤掉 "." 和 ".."（路径穿越/规范化风险），空段一并丢掉
    segs = [s for s in name.split("/") if s and s not in (".", "..")]
    name = "/".join(segs).strip("_/")
    if not name or _PATH_NAME_DOTS.match(name):
        return "mystream"
    if len(name) > 128:
        name = name[:128].strip("_/") or "mystream"
    return name


def path_name_ok(name: str) -> bool:
    """
    流名称能否原样使用。

    必须和 normalize_path_name 的判据保持一致：只要 normalize 会改动它，
    就要返回 False，界面才会提示用户「名字被改了」。
    早期版本只看有没有非法字符，导致 a__b 这种会被静默改成 a_b。
    """
    raw = (name or "").strip().strip("/")
    if not raw:
        return False
    return normalize_path_name(raw) == raw


def fmt_timecode(sec: float) -> str:
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int(sec % 3600 // 60)
    s = sec % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}"


def local_ipv4_list():
    """
    本机所有 IPv4 地址，**默认出口地址排第一**。

    界面要告诉用户「别的机器该用哪个地址拉流」，只显示 localhost 是没用的。
    排序不能按字符串字典序——那样 172.16.46.151 会压过 192.168.0.151，
    而本机默认路由明明走的是 192.168.0.x 那个网段，别人照提示的地址拉流就是连不上。
    所以：默认出口 > 其它私有网段 > 公网/虚拟网卡。
    """
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    # UDP connect 不会真的发包，但能让系统选出默认出口地址
    primary = None
    for probe in ("10.255.255.255", "8.8.8.8"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect((probe, 9))
                primary = s.getsockname()[0]
                ips.add(primary)
            finally:
                s.close()
        except OSError:
            pass
        if primary:
            break
    out = []
    for ip in ips:
        if ip.startswith("127.") or ip == "0.0.0.0":
            continue
        # 默认出口排最前，其次私有网段，公网/虚拟网卡最后
        if ip == primary:
            rank = 0
        elif ip.startswith(("192.168.", "10.", "172.16.", "172.17.", "172.18.",
                            "172.19.", "172.2", "172.30.", "172.31.")):
            rank = 1
        else:
            rank = 2
        out.append((rank, ip))
    return [ip for _, ip in sorted(out)]


def port_free(port: int, host: str = "0.0.0.0") -> bool:
    """
    TCP 端口是否空闲（IPv4 + IPv6 双栈都空闲才算空闲）。

    两个 Windows 上的坑，都踩过：
    1. 绝不能设 SO_REUSEADDR —— 它允许 bind 一个已被监听的端口，占用检测直接失效。
    2. 不能只测 0.0.0.0 —— Go 的 `:port` 绑的是双栈 [::]:port，此时 IPv4 侧
       用 SO_EXCLUSIVEADDRUSE 仍能 bind 成功，于是误报"空闲"，
       真正启动时 mediamtx 却 bind 失败。所以先测 IPv6 双栈。
    """
    # 优先 IPv6 双栈（V6ONLY=0 同时占用 IPv4 + IPv6，和 Go 的行为一致）
    if socket.has_ipv6:
        s6 = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        try:
            s6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            if os.name == "nt":
                s6.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            s6.bind(("::", port))
            return True
        except OSError:
            return False
        finally:
            s6.close()

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def udp_port_free(port: int) -> bool:
    """
    UDP 端口是否空闲（IPv4 + IPv6 双栈都空闲才算空闲）。

    和 port_free 同一个坑：Go 的 `:port` 绑的是双栈 [::]:port，
    只测 IPv4 会误报"空闲"，随后 mediamtx 启动直接
    `listen udp :8000: bind: Only one usage of each socket address` 退出。
    """
    if socket.has_ipv6:
        s6 = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        try:
            s6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            if os.name == "nt":
                s6.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            s6.bind(("::", port))
            return True
        except OSError:
            return False
        finally:
            s6.close()

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        if os.name == "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def find_free_port(start: int, end: int, udp: bool = False) -> int:
    for p in range(start, end + 1):
        if (udp_port_free(p) if udp else port_free(p)):
            return p
    return 0


def wait_port(port: int, host: str = "127.0.0.1", timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.4)
        try:
            s.connect((host, port))
            return True
        except OSError:
            time.sleep(0.15)
        finally:
            s.close()
    return False


# --------------------------------------------------------------------------
# Windows 防火墙放行
# --------------------------------------------------------------------------
# Windows 防火墙默认拦截所有入站连接。本机开发时防火墙是关的，所以一直没暴露；
# 客户机上防火墙是开的，别的机器就连不上 8554，表现为「我这边推流正常，对方拉不到」。
# 这里在启动服务器时尝试加一条命名规则（幂等，同名的先查再决定要不要加）。
# 加规则需要管理员权限，普通用户跑会失败——失败不拦程序，只返回原因让界面提示。
FW_RULE_PREFIX = "RTSP Pusher"


def _run_hidden(args: list, timeout: float = 15.0):
    """跑一个不弹窗的命令，返回 (returncode, stdout+stderr)。"""
    try:
        p = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
            timeout=timeout,
        )
        return p.returncode, decode_bytes(p.stdout or b"")
    except (OSError, subprocess.SubprocessError) as e:
        return -1, str(e)


def firewall_enabled() -> bool:
    """
    防火墙是否至少有一个配置档是开着的。

    防火墙全关时入站本来就不拦，加规则失败也无所谓——这种情况不该报错，
    否则用户会看到一个假的「防火墙未放行」警告（本机开发环境就是全关的）。
    查不出来时保守返回 True（宁可多提示，也别让用户漏掉真问题）。
    """
    if os.name != "nt":
        return False
    code, out = _run_hidden(["netsh", "advfirewall", "show", "allprofiles", "state"])
    if code != 0:
        return True
    low = out.lower()
    # 每个配置档一行 "State    ON/OFF"（中文系统是「状态 启用/禁用」）
    on = low.count("state                                 on") + out.count("状态                                  启用")
    off = low.count("state                                 off") + out.count("状态                                  禁用")
    if on or off:
        return on > 0
    # 兜底：直接找 ON / 启用 关键字
    return " on" in low or "启用" in out


def firewall_rule_exists(name: str) -> bool:
    if os.name != "nt":
        return False
    code, out = _run_hidden([
        "netsh", "advfirewall", "firewall", "show", "rule",
        f"name={name}", "dir=in",
    ])
    # 规则不存在时 netsh 返回非 0，并输出「没有与指定标准相符的规则」
    return code == 0 and name in out


def ensure_firewall_rule(port: int, udp_ports=(), name: str = "") -> tuple:
    """
    确保入站放行规则存在。返回 (是否已放行, 说明文字)。

    三种结果：
      - True, "已存在"        → 之前加过，直接用
      - True, "已添加"        → 本次加上（需要管理员权限）
      - False, 原因           → 没权限 / 非 Windows / netsh 失败
    """
    if os.name != "nt":
        return False, "非 Windows 系统，无需设置防火墙"

    # 防火墙本来就关着 → 入站不拦，加不加规则都能连，不该报错
    if not firewall_enabled():
        return True, "防火墙已关闭，无需放行"

    rule = name or f"{FW_RULE_PREFIX} (TCP {port})"
    if firewall_rule_exists(rule):
        return True, "防火墙规则已存在"

    code, out = _run_hidden([
        "netsh", "advfirewall", "firewall", "add", "rule",
        f"name={rule}",
        "dir=in", "action=allow", "protocol=TCP",
        f"localport={port}",
        "profile=any",
    ])
    if code != 0:
        low = out.lower()
        if "elevat" in low or "administrator" in low or "管理员" in out or "拒绝访问" in out or "access is denied" in low:
            return False, (f"没权限自动放行端口 {port}（需要管理员身份运行）。"
                           f"局域网其他机器连不上的话，请用管理员身份重开本程序，"
                           f"或在防火墙里手动放行 TCP {port}")
        return False, f"添加防火墙规则失败：{out.strip()[:120]}"

    # UDP 的 RTP/RTCP 也一起放行（拉流走 UDP 时需要）
    for up in udp_ports:
        if not up:
            continue
        urule = f"{FW_RULE_PREFIX} (UDP {up})"
        if firewall_rule_exists(urule):
            continue
        _run_hidden([
            "netsh", "advfirewall", "firewall", "add", "rule",
            f"name={urule}",
            "dir=in", "action=allow", "protocol=UDP",
            f"localport={up}",
            "profile=any",
        ])
    return True, f"已放行端口 {port}"


def remove_firewall_rules() -> int:
    """删掉本程序加过的所有防火墙规则，返回删掉的条数（卸载/排障用）。"""
    if os.name != "nt":
        return 0
    code, out = _run_hidden([
        "netsh", "advfirewall", "firewall", "show", "rule", "name=all", "dir=in",
    ])
    if code != 0:
        return 0
    removed = 0
    for line in out.splitlines():
        line = line.strip()
        # 输出形如：Rule Name:                            RTSP Pusher (TCP 8554)
        # 中文系统是「规则名称:」。只认自己加的规则名，绝不碰别人的。
        low = line.lower()
        if not (low.startswith("rule name:") or line.startswith("规则名称:")):
            continue
        rule = line.split(":", 1)[1].strip()
        if not rule.startswith(FW_RULE_PREFIX):
            continue
        code2, _ = _run_hidden([
            "netsh", "advfirewall", "firewall", "delete", "rule",
            f"name={rule}",
        ])
        if code2 == 0:
            removed += 1
    return removed


def cleanup_stale_tmp(max_age_seconds: float = 3600.0) -> int:
    """
    清理上次异常退出留下的临时目录。

    stop() 正常走会自己删，但程序被任务管理器强杀 / 蓝屏时来不及删，
    .tmp 下就会堆一堆 mtx_xxx、verify_xxx。这些目录里只有一个 yml 或
    ts/raw 文件，重启时清掉不心疼。

    只删超过 max_age_seconds 的：正在运行的另一个实例可能刚建好目录，
    误删会让它找不到配置文件。返回删掉的目录数。
    """
    wd = work_dir()
    removed = 0
    now = time.time()
    try:
        names = os.listdir(wd)
    except OSError:
        return 0
    for name in names:
        if not (name.startswith("mtx_") or name.startswith("verify_")):
            continue
        p = os.path.join(wd, name)
        try:
            if not os.path.isdir(p):
                continue
            if now - os.path.getmtime(p) < max_age_seconds:
                continue
            shutil.rmtree(p, ignore_errors=True)
            if not os.path.exists(p):
                removed += 1
        except OSError:
            continue
    return removed


# --------------------------------------------------------------------------
# 媒体探测
# --------------------------------------------------------------------------
def probe_media(ffprobe: str, path: str) -> dict:
    """
    返回:
      {ok, error, format, duration, size, bit_rate,
       video: {codec, profile, width, height, fps, pix_fmt, bit_rate, bframes},
       audio: {codec, channels, sample_rate, bit_rate} | None}
    """
    if not ffprobe or not os.path.isfile(ffprobe):
        return {"ok": False, "error": "找不到 ffprobe"}
    if not path or not os.path.isfile(path):
        return {"ok": False, "error": "文件不存在"}

    args = [ffprobe, "-v", "error", "-hide_banner",
            "-show_entries",
            "stream=index,codec_type,codec_name,profile,width,height,"
            "r_frame_rate,avg_frame_rate,pix_fmt,bit_rate,channels,"
            "sample_rate,has_b_frames",
            "-show_entries", "format=format_name,duration,size,bit_rate",
            "-of", "json", path]
    try:
        r = subprocess.run(args, capture_output=True, timeout=30,
                           creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "ffprobe 超时"}
    except OSError as e:
        return {"ok": False, "error": f"ffprobe 启动失败: {e}"}

    if r.returncode != 0:
        return {"ok": False, "error": decode_bytes(r.stderr).strip()[:300] or "ffprobe 解析失败"}

    try:
        data = json.loads(decode_bytes(r.stdout))
    except json.JSONDecodeError:
        return {"ok": False, "error": "ffprobe 输出无法解析"}

    info = {"ok": True, "error": "", "video": None, "audio": None,
            "format": "", "duration": 0.0, "size": 0, "bit_rate": 0}

    fmt = data.get("format") or {}
    info["format"] = fmt.get("format_name", "")
    try:
        info["duration"] = float(fmt.get("duration") or 0)
    except ValueError:
        info["duration"] = 0.0
    try:
        info["size"] = int(fmt.get("size") or 0)
    except ValueError:
        info["size"] = 0
    try:
        info["bit_rate"] = int(fmt.get("bit_rate") or 0)
    except ValueError:
        info["bit_rate"] = 0

    for st in data.get("streams") or []:
        ctype = st.get("codec_type")
        if ctype == "video" and info["video"] is None:
            fps = 0.0
            for key in ("r_frame_rate", "avg_frame_rate"):
                raw = st.get(key) or ""
                if "/" in raw:
                    try:
                        num, den = raw.split("/")
                        if float(den) > 0:
                            fps = float(num) / float(den)
                            break
                    except (ValueError, ZeroDivisionError):
                        pass
            try:
                vbr = int(st.get("bit_rate") or 0)
            except ValueError:
                vbr = 0
            info["video"] = {
                "codec": (st.get("codec_name") or "").lower(),
                "profile": st.get("profile") or "",
                "width": int(st.get("width") or 0),
                "height": int(st.get("height") or 0),
                "fps": fps,
                "pix_fmt": st.get("pix_fmt") or "",
                "bit_rate": vbr,
                "bframes": int(st.get("has_b_frames") or 0),
            }
        elif ctype == "audio" and info["audio"] is None:
            try:
                abr = int(st.get("bit_rate") or 0)
            except ValueError:
                abr = 0
            info["audio"] = {
                "codec": (st.get("codec_name") or "").lower(),
                "channels": int(st.get("channels") or 0),
                "sample_rate": int(st.get("sample_rate") or 0),
                "bit_rate": abr,
            }
    return info


def probe_keyframes(ffprobe: str, path: str, limit: float = 60.0):
    """
    统计前 limit 秒内的关键帧，返回 (关键帧数, 最大 GOP 间隔秒)。
    只读 packet 头部，很快。
    """
    if not ffprobe:
        return 0, 0.0
    args = [ffprobe, "-v", "error", "-select_streams", "v:0",
            "-read_intervals", f"%+{int(limit)}",
            "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", path]
    try:
        r = subprocess.run(args, capture_output=True, timeout=40,
                           creationflags=CREATE_NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError):
        return 0, 0.0
    times = []
    for line in decode_bytes(r.stdout).splitlines():
        parts = line.split(",")
        if len(parts) < 2:
            continue
        if "K" in parts[1]:
            try:
                times.append(float(parts[0]))
            except ValueError:
                pass
    if len(times) < 2:
        return len(times), 0.0
    gaps = [b - a for a, b in zip(times, times[1:]) if b > a]
    return len(times), (max(gaps) if gaps else 0.0)


# --------------------------------------------------------------------------
# NAL 分析（验证 IDR 是否带参数集）
# --------------------------------------------------------------------------
def _split_annexb(data: bytes, codec: str = "h264"):
    """
    把 Annex-B 字节流切成 [(nal_type, payload_len), ...]

    ⚠ 两种编码的 NAL 头长度不同，必须分开算，否则类型全是错的：
      H.264: 头 1 字节，type = b0 & 0x1F
      H.265: 头 2 字节，type = (b0 >> 1) & 0x3F
    早期版本对 HEVC 也套用 H.264 的算法，导致 VPS/SPS/PPS/IDR 一个都认不出来
    （实测 4 秒的 HEVC 流本应有 4 个 IDR + 8 组参数集，却全被误判成 0）。
    """
    n = len(data)
    i = 0
    out = []
    starts = []
    while i < n - 3:
        if data[i:i + 4] == b"\x00\x00\x00\x01":
            starts.append((i + 4, i))
            i += 4
        elif data[i:i + 3] == b"\x00\x00\x01":
            starts.append((i + 3, i))
            i += 3
        else:
            i += 1
    for idx, (payload_start, _) in enumerate(starts):
        end = starts[idx + 1][1] if idx + 1 < len(starts) else n
        if payload_start >= n or end <= payload_start:
            continue
        if codec == "hevc":
            nal_type = (data[payload_start] >> 1) & 0x3F
        else:
            nal_type = data[payload_start] & 0x1F
        out.append((nal_type, end - payload_start))
    return out


# HEVC 的随机接入点：19=IDR_W_RADL 20=IDR_N_LP 21=CRA_NUT
# （很多编码器用 CRA 做关键帧，只认 19 会漏掉一半）
HEVC_IDR_TYPES = {19, 20, 21}


def analyze_nals(path: str, codec: str):
    """
    返回 {ok, total, idr, idr_with_params, need, error}
    对 H.264 检查 SPS(7)/PPS(8)，H.265 检查 VPS(32)/SPS(33)/PPS(34)。
    """
    if codec == "hevc":
        idr_types, need = HEVC_IDR_TYPES, {32, 33, 34}
    else:
        idr_types, need = {5}, {7, 8}
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        return {"ok": False, "error": str(e)}

    nals = _split_annexb(data, codec)
    if not nals:
        return {"ok": False, "error": "没有解析到 NAL 单元（文件为空或格式不对）"}

    idr_idx = [k for k, (t, _) in enumerate(nals) if t in idr_types]
    good = 0
    for k in idr_idx:
        window = {t for t, _ in nals[max(0, k - 6):k]}
        if need.issubset(window):
            good += 1
    return {"ok": True, "error": "", "total": len(nals), "idr": len(idr_idx),
            "idr_with_params": good, "need": need}


def verify_stream(ffmpeg: str, url: str, codec: str, seconds: float = 4.0,
                  transport: str = "tcp"):
    """
    拉流 N 秒 → 转 mpegts → 抽裸流 → 扫描 NAL。
    返回 analyze_nals 的结果 + {bytes, error}
    """
    if not ffmpeg:
        return {"ok": False, "error": "找不到 ffmpeg"}
    tmpdir = tempfile.mkdtemp(prefix="verify_", dir=work_dir())
    ts = os.path.join(tmpdir, "pull.ts")
    raw = os.path.join(tmpdir, "pull.raw")
    try:
        r1 = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
             "-rtsp_transport", transport, "-i", url,
             "-t", str(seconds), "-map", "0:v:0", "-c", "copy",
             "-f", "mpegts", ts],
            capture_output=True, timeout=seconds + 40, creationflags=CREATE_NO_WINDOW)
        err = decode_bytes(r1.stderr).strip()
        if not os.path.isfile(ts) or os.path.getsize(ts) == 0:
            return {"ok": False, "error": f"拉流失败（无数据）：{err[:200] or '未知原因'}"}

        r2 = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
             "-i", ts, "-map", "0:v:0", "-c", "copy",
             "-f", ("hevc" if codec == "hevc" else "h264"), raw],
            capture_output=True, timeout=60, creationflags=CREATE_NO_WINDOW)
        if not os.path.isfile(raw) or os.path.getsize(raw) == 0:
            return {"ok": False,
                    "error": f"抽取裸流失败：{decode_bytes(r2.stderr).strip()[:200]}"}

        res = analyze_nals(raw, codec)
        res["bytes"] = os.path.getsize(ts)
        return res
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "验证超时"}
    except OSError as e:
        return {"ok": False, "error": f"验证出错：{e}"}
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# --------------------------------------------------------------------------
# 推流参数组装
# --------------------------------------------------------------------------
def choose_audio_mode(media: dict, user_choice: str) -> tuple:
    """
    返回 (ffmpeg 参数列表, 说明文字)
    user_choice: auto / copy / drop / aac
    """
    audio = (media or {}).get("audio")
    if not audio:
        return [], "无音轨"

    codec = audio.get("codec", "")
    if user_choice == "drop":
        return [], f"丢弃音轨（{AUDIO_DISPLAY.get(codec, codec)}）"

    if user_choice == "aac":
        return (["-map", "0:a:0", "-c:a", "aac", "-b:a", "128k", "-ar", "44100"],
                f"音频转 AAC（{AUDIO_DISPLAY.get(codec, codec)} → AAC 128k）")

    if user_choice == "copy":
        if codec in RTSP_AUDIO_OK:
            return (["-map", "0:a:0", "-c:a", "copy"],
                    f"音频复制（{AUDIO_DISPLAY.get(codec, codec)}）")
        return (["-map", "0:a:0", "-c:a", "aac", "-b:a", "128k", "-ar", "44100"],
                f"{AUDIO_DISPLAY.get(codec, codec)} 不被 RTSP 支持，音频转 AAC")

    # auto
    if codec in RTSP_AUDIO_OK:
        return (["-map", "0:a:0", "-c:a", "copy"],
                f"音频复制（{AUDIO_DISPLAY.get(codec, codec)}）")
    return [], f"丢弃音轨（{AUDIO_DISPLAY.get(codec, codec)} 不被 RTSP 支持）"


def build_push_args(ffmpeg: str, media: dict, path: str, url: str, *,
                    transport: str = "tcp", loop: bool = False,
                    start_sec=None, audio_mode: str = "auto",
                    extra_args=None) -> tuple:
    """
    组装 ffmpeg 命令。视频永远 -c:v copy，绝不重编码。
    返回 (args_list, 说明字典)
    """
    video = (media or {}).get("video") or {}
    codec = video.get("codec", "")

    args = [ffmpeg, "-hide_banner", "-nostats", "-loglevel", "warning",
            "-progress", "pipe:1"]

    if start_sec is not None and start_sec > 0:
        args += ["-ss", fmt_timecode(start_sec)]
    if loop:
        args += ["-stream_loop", "-1"]
    args += ["-re", "-i", path]

    args += ["-map", "0:v:0", "-c:v", "copy"]

    notes = {"video": f"视频复制 {codec or '?'}（不重编码）"}
    bsf = VIDEO_BSF.get(codec)
    if bsf:
        args += ["-bsf:v", bsf]
        notes["bsf"] = bsf
        notes["spspps"] = "已启用带内参数集：每个 IDR 前都会带 SPS/PPS"
    else:
        notes["bsf"] = ""
        notes["spspps"] = f"注意：{codec or '该编码'} 没有对应 annexb 滤镜，参数集只走 SDP"

    a_args, a_note = choose_audio_mode(media, audio_mode)
    args += a_args
    notes["audio"] = a_note

    if extra_args:
        args += list(extra_args)

    args += ["-f", "rtsp", "-rtsp_transport", transport, url]
    return args, notes


# --------------------------------------------------------------------------
# 进程封装
# --------------------------------------------------------------------------
class _LineReader(threading.Thread):
    """后台读取子进程输出流，逐行回调。"""

    def __init__(self, stream, callback, name="reader"):
        super().__init__(daemon=True, name=name)
        self.stream = stream
        self.callback = callback
        self._stop = threading.Event()

    def run(self):
        try:
            while not self._stop.is_set():
                raw = self.stream.readline()
                if not raw:
                    break
                try:
                    self.callback(decode_bytes(raw).rstrip("\r\n"))
                except Exception:
                    pass
        except (ValueError, OSError):
            pass

    def stop(self):
        self._stop.set()


class MediaMTXServer:
    """内置 RTSP 服务器（mediamtx）管理。"""

    def __init__(self, exe: str, on_log=None, on_state=None):
        self.exe = exe
        self.proc = None
        self.port = 0
        self._reader = None
        self._on_log = on_log or (lambda s: None)
        self._on_state = on_state or (lambda ok, msg: None)
        self._readers = set()
        self._lock = threading.Lock()
        # start/stop 必须串行：GUI 里「推流时自动拉起服务器」是后台线程做的，
        # 用户这时再点「启动服务器」就会两个线程同时进来。实测并发 4 个线程
        # 会让 self.proc 被另一个线程的 stop() 置 None，接着 self.proc.poll()
        # 直接 AttributeError 崩掉。用独立的可重入锁，别和 _lock（只护 _readers）混用。
        self._lifecycle_lock = threading.RLock()
        self._fw_ok = False
        self._fw_msg = ""

    # -- 生命周期 --------------------------------------------------------
    def start(self, port: int = 8554, allow_udp: bool = True,
              rtp_port: int = 0, rtcp_port: int = 0) -> tuple:
        with self._lifecycle_lock:
            return self._start_locked(port, allow_udp, rtp_port, rtcp_port)

    def _start_locked(self, port: int, allow_udp: bool,
                      rtp_port: int, rtcp_port: int) -> tuple:
        if self.running:
            return True, "服务器已在运行"
        if not self.exe or not os.path.isfile(self.exe):
            return False, "找不到 mediamtx.exe（应放在程序目录的 mediamtx 文件夹）"
        if not port_free(port):
            return False, f"端口 {port} 已被占用，请换一个端口"

        transports = "[tcp, udp]" if allow_udp else "[tcp]"
        # UDP 模式下 mediamtx 的 RTP/RTCP 端口是共享的（所有客户端复用一个端口），
        # 所以固定成 8000/8001 更好排查；被占用时再往后找。
        if allow_udp:
            rtp_port = rtp_port or find_free_port(8000, 8999, udp=True)
            rtcp_port = rtcp_port or find_free_port(rtp_port + 1, 9100, udp=True)
            if not rtp_port or not rtcp_port:
                return False, "找不到可用的 RTP/RTCP UDP 端口"

        cfg = [
            "logLevel: info",
            "logDestinations: [stdout]",
            "readTimeout: 10s",
            "writeTimeout: 10s",
            "api: no",
            "metrics: no",
            "pprof: no",
            "playback: no",
            "rtsp: yes",
            f"rtspAddress: :{port}",
            f"rtspTransports: {transports}",
            'rtspEncryption: "no"',
        ]
        if allow_udp:
            cfg += [f"rtpAddress: :{rtp_port}", f"rtcpAddress: :{rtcp_port}"]
        cfg += ["rtmp: no", "hls: no", "webrtc: no", "srt: no",
                "paths:", "  all_others:"]

        tmpdir = tempfile.mkdtemp(prefix="mtx_", dir=work_dir())
        cfg_path = os.path.join(tmpdir, "mediamtx.yml")
        try:
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write("\n".join(cfg) + "\n")
        except OSError as e:
            shutil.rmtree(tmpdir, ignore_errors=True)
            return False, f"写配置失败: {e}"
        self._cfg_path = cfg_path
        self._tmpdir = tmpdir

        try:
            self.proc = spawn(
                [self.exe, cfg_path],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
        except OSError as e:
            # 启动失败必须清掉刚建的临时目录，否则每失败一次就留一个 mtx_xxx
            shutil.rmtree(tmpdir, ignore_errors=True)
            self._tmpdir = None
            self._cfg_path = None
            return False, f"mediamtx 启动失败: {e}"

        self.port = port
        proc = self.proc          # 存本地引用：stop() 会把 self.proc 置 None
        self._reader = _LineReader(proc.stdout, self._handle_line, "mediamtx")
        self._reader.start()

        if not wait_port(port, timeout=8.0):
            code = proc.poll()
            self.stop()
            if code is not None:
                return False, f"mediamtx 退出（代码 {code}），请查看日志"
            return False, f"等待端口 {port} 就绪超时"

        # 端口能连上不代表是我们自己启动的那个 mediamtx：
        # 若端口被别的进程占着，我们的进程会 bind 失败并退出，而 wait_port 照样连得上。
        # 所以必须再确认自己的进程还活着。
        time.sleep(0.35)
        code = proc.poll()
        if code is not None:
            self.stop()
            return False, (f"mediamtx 启动后立即退出（代码 {code}），"
                           f"端口 {port} 可能被其他程序占用，请查看日志或换端口")

        self._on_state(True, f"服务器运行中 :{port}")
        self._on_log(f"[服务器] MediaMTX 已启动，监听 rtsp://0.0.0.0:{port}")

        # 防火墙：本机开发时是关的，客户机上开着会拦入站，别的机器连不上。
        # 加规则要管理员权限，失败只提示不拦。
        try:
            udp_list = [rtp_port, rtcp_port] if allow_udp else []
            fw_ok, fw_msg = ensure_firewall_rule(port, udp_list)
            self._fw_ok = fw_ok
            self._fw_msg = fw_msg
            if fw_ok:
                self._on_log(f"[防火墙] {fw_msg}")
            else:
                self._on_log(f"[防火墙] {fw_msg}")
        except Exception as e:  # 防火墙逻辑绝不能拖垮推流
            self._fw_ok = False
            self._fw_msg = f"防火墙检查异常: {e}"
            self._on_log(f"[防火墙] {self._fw_msg}")

        return True, f"服务器已启动（端口 {port}）"

    def stop(self):
        with self._lifecycle_lock:
            self._stop_locked()

    def _stop_locked(self):
        proc = self.proc
        self.proc = None
        self.port = 0
        with self._lock:
            self._readers.clear()
        if self._reader:
            self._reader.stop()
            self._reader = None
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except (subprocess.TimeoutExpired, OSError):
                try:
                    proc.kill()
                except OSError:
                    pass
        tmpdir = getattr(self, "_tmpdir", None)
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
            self._tmpdir = None
        self._on_state(False, "服务器未启动")

    @property
    def running(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    # -- 日志解析：统计在线拉流数 ----------------------------------------
    def _handle_line(self, line: str):
        if not line:
            return
        self._on_log("[服务器] " + line)
        m = re.search(r"\[session ([0-9a-f]+)\] is reading from path '([^']+)'", line)
        if m:
            with self._lock:
                self._readers.add(m.group(1))
        m = re.search(r"\[session ([0-9a-f]+)\] destroyed", line)
        if m:
            with self._lock:
                self._readers.discard(m.group(1))

    @property
    def reader_count(self) -> int:
        with self._lock:
            return len(self._readers)


class Pusher:
    """ffmpeg 推流进程管理。"""

    def __init__(self, on_log=None, on_progress=None, on_exit=None):
        self.proc = None
        self._log_reader = None
        self._prog_reader = None
        self._on_log = on_log or (lambda s: None)
        self._on_progress = on_progress or (lambda d: None)
        self._on_exit = on_exit or (lambda code: None)
        self._stopping = False
        self._args = None          # 记住命令行，自动重连时复用
        self._auto_retry = False   # 是否启用「断了自动重连」
        self._retry_delay = 2.0    # 首次重试间隔（秒），失败后翻倍
        self._retry_max = 15.0     # 重试间隔上限
        self._retry_count = 0
        self._retry_timer = None
        # start/stop 串行化。GUI 的「开始推流」和「停止推流」都在后台线程里跑，
        # 连点两下就会并发进来。实测 6 线程并发 start 会起 7 个 ffmpeg，
        # stop() 只收得掉 1 个，剩下 6 个变成孤儿一直推流 —— 必须加锁。
        self._lifecycle_lock = threading.RLock()

    @property
    def running(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    @property
    def busy(self) -> bool:
        """进程活着，或者正在等待自动重连 —— 都算「推流任务还在」。"""
        return self.running or bool(self._retry_timer and self._retry_timer.is_alive())

    def start(self, args: list, auto_retry: bool = False) -> tuple:
        with self._lifecycle_lock:
            if self.running:
                return False, "已在推流中"
            self._args = list(args)
            self._auto_retry = auto_retry
            self._retry_count = 0
            return self._spawn()

    def _spawn(self) -> tuple:
        args = self._args
        if not args:
            return False, "没有可用的推流命令"
        try:
            self.proc = spawn(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as e:
            return False, f"ffmpeg 启动失败: {e}"

        self._stopping = False
        proc = self.proc
        self._log_reader = _LineReader(proc.stderr, self._on_log, "ffmpeg-log")
        self._prog_reader = _LineReader(proc.stdout, self._handle_progress, "ffmpeg-prog")
        self._log_reader.start()
        self._prog_reader.start()
        threading.Thread(target=self._wait_exit, args=(proc,),
                         daemon=True, name="ffmpeg-wait").start()
        return True, "推流已启动"

    def _handle_progress(self, line: str):
        if "=" not in line:
            return
        key, _, value = line.partition("=")
        key = key.strip()
        if key not in ("out_time_us", "out_time_ms", "fps", "bitrate", "total_size",
                       "speed", "progress", "out_time"):
            return
        self._on_progress({key: value.strip()})

    def _wait_exit(self, proc):
        if not proc:
            return
        code = proc.wait()
        # 等日志线程把剩余内容读完
        time.sleep(0.2)
        # 只有当前进程还是自己时才清空，否则会把后来启动的新进程引用抹掉
        if self.proc is proc:
            self.proc = None

        # 用户主动停止 / 关闭窗口 → 不重连
        if self._stopping or not self._auto_retry:
            self._on_exit(code)
            return

        # 自动重连：ffmpeg 自己退了（断网、服务器重启、被踢下线），
        # 用户点过一次「开始推流」就该一直推下去，不能让他守着手动点。
        self._retry_count += 1
        delay = min(self._retry_delay * (2 ** (self._retry_count - 1)),
                    self._retry_max)
        self._on_log(f"[自动重连] ffmpeg 退出（代码 {code}），"
                     f"{delay:.0f} 秒后第 {self._retry_count} 次重试…")
        self._on_progress({"progress": "retrying"})
        self._retry_timer = threading.Timer(delay, self._retry_tick)
        self._retry_timer.daemon = True
        self._retry_timer.start()

    def _retry_tick(self):
        with self._lifecycle_lock:
            if self._stopping or not self._auto_retry:
                return
            ok, msg = self._spawn()
        if ok:
            self._on_log(f"[自动重连] 第 {self._retry_count} 次重连成功")
            self._on_progress({"progress": "reconnected"})
            self._retry_count = 0
        else:
            self._retry_count += 1
            delay = min(self._retry_delay * (2 ** (self._retry_count - 1)),
                        self._retry_max)
            self._on_log(f"[自动重连] 重连失败：{msg}，{delay:.0f} 秒后再试…")
            self._retry_timer = threading.Timer(delay, self._retry_tick)
            self._retry_timer.daemon = True
            self._retry_timer.start()

    def stop(self, timeout: float = 4.0) -> str:
        with self._lifecycle_lock:
            return self._stop_locked(timeout)

    def _stop_locked(self, timeout: float) -> str:
        proc = self.proc
        # 停掉待触发的重连定时器，否则停止后还会自己爬起来
        if self._retry_timer:
            self._retry_timer.cancel()
            self._retry_timer = None
        self._retry_count = 0
        self._auto_retry = False
        if not proc or proc.poll() is not None:
            return "未在推流"
        self._stopping = True
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.write(b"q\n")
                proc.stdin.flush()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=timeout)
            return "已停止"
        except subprocess.TimeoutExpired:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2)
            return "已强制停止"
        except (subprocess.TimeoutExpired, OSError):
            try:
                proc.kill()
            except OSError:
                pass
            return "已强制结束"


# --------------------------------------------------------------------------
# 设置持久化
# --------------------------------------------------------------------------
def settings_path() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "RTSPPusher")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "settings.json")


DEFAULT_SETTINGS = {
    "last_dir": "",
    "port": 8554,
    "allow_udp": True,
    "path_name": "mystream",
    "transport": "tcp",
    "loop": True,
    "start": "",
    "audio_mode": "auto",
    "use_builtin_server": True,
    "server_host": "localhost",
    "custom_url": "",
}


def load_settings() -> dict:
    cfg = dict(DEFAULT_SETTINGS)
    try:
        with open(settings_path(), "r", encoding="utf-8") as f:
            cfg.update(json.load(f) or {})
    except (OSError, json.JSONDecodeError):
        pass
    return cfg


def save_settings(cfg: dict):
    try:
        with open(settings_path(), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
