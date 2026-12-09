# -*- coding: utf-8 -*-
"""
RTSP Pusher 入口。
打包时作为 PyInstaller 的入口脚本；开发时也可以直接 python main.py 运行。

带 --selftest <输出json> 参数时不开界面，改为跑一遍自检并把结果写进 json
（打包成 --windowed 后没有控制台，只能用文件回报）。
"""
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "app"))


def _selftest(out_path, sample=None):
    """验证打包后的程序能不能找到并跑起内置的 ffmpeg / mediamtx。"""
    import time

    t0 = time.time()
    import core

    result = {"frozen": bool(getattr(sys, "frozen", False)),
              "app_root": core.app_root(),
              "bundle_dir": core.bundle_dir(),
              "work_dir": core.work_dir(),
              "meipass": getattr(sys, "_MEIPASS", None),
              "bins": {}, "steps": [], "ok": True}

    def step(name, ok, extra=""):
        result["steps"].append({"name": name, "ok": bool(ok), "extra": str(extra)})
        if not ok:
            result["ok"] = False

    bins = core.binaries()
    result["bins"] = bins
    for k, v in bins.items():
        step(f"找到 {k}", bool(v), v or "未找到")
    result["t_find_bins"] = round(time.time() - t0, 2)

    if not result["ok"]:
        return result

    # 真的把服务器拉起来，再推一次流、拉一次流
    port = core.find_free_port(18700, 18800)
    step("找到空闲端口", port > 0, port)
    srv = core.MediaMTXServer(bins["mediamtx"])
    ok, msg = srv.start(port=port)
    step("mediamtx 启动", ok, msg)
    if not ok:
        return result

    src = sample
    if not src or not os.path.isfile(src):
        step("找到样例视频", False, src or "未指定")
        srv.stop()
        return result
    step("找到样例视频", True, src)

    media = core.probe_media(bins["ffprobe"], src)
    step("ffprobe 探测", media.get("ok"), media.get("error", "") or src)
    if not media.get("ok"):
        srv.stop()
        return result

    url = f"rtsp://127.0.0.1:{port}/selftest"
    args, _ = core.build_push_args(bins["ffmpeg"], media, src, url,
                                   loop=True, audio_mode="auto")
    p = core.Pusher()
    ok, msg = p.start(args)
    step("ffmpeg 推流", ok, msg)
    time.sleep(3)
    step("推流存活", p.running)
    vcodec = (media.get("video") or {}).get("codec", "")
    res = core.verify_stream(bins["ffmpeg"], url,
                             "hevc" if vcodec == "hevc" else "h264",
                             seconds=5.0)
    step("拉流验证", res.get("ok"), res.get("error", ""))
    p.stop(timeout=2.0)
    srv.stop()
    step("端口已释放", core.port_free(port), port)
    result["total_seconds"] = round(time.time() - t0, 2)
    return result


def _arg(name, default=None):
    """取 --name value 形式的参数值。"""
    if name not in sys.argv:
        return default
    i = sys.argv.index(name)
    return sys.argv[i + 1] if len(sys.argv) > i + 1 else default


def main():
    if "--selftest" in sys.argv:
        out = _arg("--selftest") or os.path.join(
            os.environ.get("TEMP", "."), "rtsp_selftest.json")
        # --windowed 打包后没有控制台，sys.stdout 是 None，print 会炸；
        # 这里统一把输出重定向到文件，顺便留个现场。
        log_path = out + ".log"
        try:
            logf = open(log_path, "w", encoding="utf-8", buffering=1)
            sys.stdout = logf
            sys.stderr = logf
        except OSError:
            pass
        try:
            res = _selftest(out, _arg("--sample"))
        except Exception as e:  # noqa: BLE001 - 自检要如实记录任何异常
            import traceback
            res = {"ok": False, "error": f"{type(e).__name__}: {e}",
                   "traceback": traceback.format_exc()}
        with open(out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
        return 0 if res.get("ok") else 1

    from gui import main as gui_main
    gui_main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
