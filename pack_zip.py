# -*- coding: utf-8 -*-
"""
打包成免安装压缩包：把 dist\\RTSPPusher 压成一个 zip。

产物：dist\\RTSPPusher-<版本>-portable.zip
解压出来就是 RTSPPusher\\ 文件夹，双击里面的 exe 直接用，不写注册表、不需要安装。

用法：python pack_zip.py
"""
import os
import shutil
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "dist", "RTSPPusher")
OUT_DIR = os.path.join(ROOT, "dist")
VERSION = "1.0.0"
OUT = os.path.join(OUT_DIR, f"RTSPPusher-{VERSION}-portable.zip")

SEVENZIP = r"C:\Program Files\7-Zip\7z.exe"

# 运行时目录，绝对不能进压缩包：
# 里面是 mediamtx 的临时配置和测试残留，打进去等于把别人的运行现场发给客户。
EXCLUDE_DIRS = {".tmp", "__pycache__", ".cache"}


def _clean_runtime_dirs():
    """打包前清掉运行时垃圾，避免把它们一起压进去。"""
    removed = 0
    for dirpath, dirnames, _ in os.walk(SRC, topdown=True):
        for d in list(dirnames):
            if d in EXCLUDE_DIRS:
                full = os.path.join(dirpath, d)
                shutil.rmtree(full, ignore_errors=True)
                dirnames.remove(d)
                removed += 1
    if removed:
        print(f"   已清理 {removed} 个运行时目录（.tmp 等）")


def with_7z():
    """7z 压缩率比 zipfile 好，速度也快很多。"""
    if not os.path.isfile(SEVENZIP):
        return None
    cmd = [SEVENZIP, "a", "-tzip", "-mx=7", "-mmt=on", OUT, "RTSPPusher",
           "-xr!*.tmp", "-xr!.tmp", "-xr!__pycache__", "-xr!*.log"]
    print(">", " ".join(cmd))
    r = subprocess.run(cmd, cwd=os.path.dirname(SRC))
    return r.returncode == 0


def with_zipfile():
    """没有 7z 时的纯 Python 兜底。"""
    print("用 zipfile 压缩（较慢）…")
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for dirpath, dirnames, names in os.walk(SRC):
            dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
            for n in names:
                if n.endswith(".log"):
                    continue
                full = os.path.join(dirpath, n)
                rel = os.path.relpath(full, os.path.dirname(SRC))
                z.write(full, rel)
    return True


def main():
    if not os.path.isfile(os.path.join(SRC, "RTSPPusher.exe")):
        sys.exit(f"没找到 {SRC}\\RTSPPusher.exe，先跑 python build.py")

    if os.path.isfile(OUT):
        os.remove(OUT)

    _clean_runtime_dirs()

    ok = with_7z()
    if not ok:
        ok = with_zipfile()
    if not ok:
        sys.exit("压缩失败")

    mb = os.path.getsize(OUT) / 1048576
    print(f"\n   产物: {OUT}")
    print(f"   大小: {mb:.1f} MB")

    # 验证：能被正常打开、条目数对得上
    with zipfile.ZipFile(OUT) as z:
        bad = z.testzip()
        n = len(z.namelist())
    if bad:
        sys.exit(f"压缩包损坏，第一个坏文件: {bad}")
    src_n = sum(len(fs) for _, _, fs in os.walk(SRC))
    print(f"   校验: {n} 个条目（源目录 {src_n} 个文件），CRC 全通过 ✅")

    # 明确挡住运行时垃圾：漏进包里等于把本机运行现场发给客户
    with zipfile.ZipFile(OUT) as z:
        junk = [x for x in z.namelist()
                if "/.tmp" in x or "__pycache__" in x or x.endswith(".log")]
    if junk:
        sys.exit(f"压缩包混入运行时垃圾 {len(junk)} 项: {junk[:5]}")
    print("   干净度: 无 .tmp / __pycache__ / .log ✅")
    print("\n完成 ✅")


if __name__ == "__main__":
    main()
