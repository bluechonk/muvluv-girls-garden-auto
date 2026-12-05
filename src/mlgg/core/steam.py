"""定位 Steam 安装路径与游戏安装目录，并启动游戏。

不做路径硬编码：Steam 可能装在任意盘、库目录可能分散在多处，
因此走注册表 → libraryfolders.vdf → appmanifest 这条链路动态解析。

启动优先用 steam://rungameid 协议，让 Steam 自己处理登录态、更新检查、
Steamworks 初始化；直接跑 exe 只作为 Steam 未运行时的兜底。
"""

from __future__ import annotations

import ctypes
import re
import subprocess
import time
from pathlib import Path

APP_ID = "4789870"
EXE_NAME = "muv_luv_girlsgarden_cl.exe"

# 注册表候选：HKCU 的 SteamPath 是正斜杠格式，HKLM 的是反斜杠
_REG_KEYS = [
    (r"HKCU\Software\Valve\Steam", "SteamPath"),
    (r"HKLM\SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
    (r"HKLM\SOFTWARE\Valve\Steam", "InstallPath"),
]


def find_steam_root() -> Path | None:
    """从注册表读取 Steam 安装根目录。"""
    for key, value in _REG_KEYS:
        try:
            out = subprocess.run(
                ["reg", "query", key, "/v", value],
                capture_output=True,
                text=True,
                encoding="mbcs",
                errors="replace",
                timeout=5,
            )
            if out.returncode != 0:
                continue
            m = re.search(rf"{value}\s+REG_SZ\s+(.+)", out.stdout)
            if not m:
                continue
            p = Path(m.group(1).strip().replace("/", "\\"))
            if p.is_dir():
                return p
        except (subprocess.SubprocessError, OSError):
            continue
    return None


def _parse_vdf_paths(text: str) -> list[Path]:
    """从 libraryfolders.vdf 抽出所有库路径。"""
    paths: list[Path] = []
    for m in re.finditer(r'"path"\s+"([^"]+)"', text):
        raw = m.group(1).replace("\\\\", "\\")
        p = Path(raw)
        if p.is_dir():
            paths.append(p)
    return paths


def find_libraries(steam_root: Path) -> list[Path]:
    """列出所有 Steam 库目录，包含默认的 steamapps 所在目录。"""
    libs: list[Path] = []
    vdf = steam_root / "steamapps" / "libraryfolders.vdf"
    if vdf.is_file():
        try:
            text = vdf.read_text(encoding="utf-8", errors="replace")
            libs.extend(_parse_vdf_paths(text))
        except OSError:
            pass
    # 默认库目录兜底
    default = steam_root
    if default not in libs and (default / "steamapps").is_dir():
        libs.insert(0, default)
    return libs


def find_game_dir() -> Path | None:
    """遍历所有库，找到本游戏的安装目录。"""
    steam_root = find_steam_root()
    if steam_root is None:
        return None
    for lib in find_libraries(steam_root):
        acf = lib / "steamapps" / f"appmanifest_{APP_ID}.acf"
        if not acf.is_file():
            continue
        try:
            text = acf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = re.search(r'"installdir"\s+"([^"]+)"', text)
        if not m:
            continue
        game_dir = lib / "steamapps" / "common" / m.group(1)
        if (game_dir / EXE_NAME).is_file():
            return game_dir
    return None


def is_running() -> bool:
    """游戏进程是否在运行。

    不用 tasklist + /FI 过滤：实测该过滤在进程名匹配上不可靠（进程明明在跑却返回空）。
    改为遍历进程快照按可执行文件名精确比对，与 mlgg.core.window.find_pids 同源。
    """
    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == INVALID_HANDLE_VALUE or not snap:
        return False
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    target = EXE_NAME.lower()
    try:
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == target:
                return True
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return False


def kill(timeout: float = 20.0) -> bool:
    """结束游戏进程，等它真的消失后返回。

    游戏卡在 LOADING 转圈时任何点击都不会有响应，程序层面无解，只能杀进程重开。
    实测迷宫探索页连续点二十多次「探索准备」，画面停在 LOADING 不动。

    用 TerminateProcess 而不是 taskkill：不依赖外部命令，也省掉解析 GBK 输出。
    """
    import mlgg.core.window

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    PROCESS_TERMINATE = 0x0001

    pids = mlgg.core.window.find_pids(mlgg.core.window.DEFAULT_EXE)
    if not pids:
        return True
    for pid in pids:
        handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
        if handle:
            kernel32.TerminateProcess(handle, 1)
            kernel32.CloseHandle(handle)

    deadline = time.time() + timeout
    while time.time() < deadline:
        if not is_running():
            return True
        time.sleep(0.5)
    return not is_running()


def launch() -> tuple[bool, str]:
    """启动游戏，返回 (是否成功, 说明)。

    先走 Steam 协议，这样 Steamworks 能正常初始化；协议失败再直接跑 exe。
    """
    if is_running():
        return True, "游戏已在运行"

    try:
        ctypes.windll.shell32.ShellExecuteW(None, "open", f"steam://rungameid/{APP_ID}", None, None, 1)
        if _wait_for_process(timeout=90):
            return True, "已通过 Steam 协议启动"
        protocol_note = "Steam 协议启动后 90 秒内未检测到进程"
    except OSError as exc:
        protocol_note = f"Steam 协议启动失败: {exc}"

    game_dir = find_game_dir()
    if game_dir is None:
        return False, f"{protocol_note}；且未找到游戏安装目录"

    exe = game_dir / EXE_NAME
    try:
        subprocess.Popen([str(exe)], cwd=str(game_dir))
    except OSError as exc:
        return False, f"{protocol_note}；直接启动失败: {exc}"

    if _wait_for_process(timeout=90):
        return True, f"已直接启动 {exe}"
    return False, f"{protocol_note}；直接启动后 90 秒内未检测到进程"


def _wait_for_process(timeout: float, interval: float = 1.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if is_running():
            return True
        time.sleep(interval)
    return False


def describe() -> str:
    """输出解析到的路径信息，供诊断。"""
    root = find_steam_root()
    lines = [f"Steam 根目录: {root or '(未找到)'}"]
    if root:
        libs = find_libraries(root)
        lines.append(f"库目录 {len(libs)} 个:")
        for lib in libs:
            acf = lib / "steamapps" / f"appmanifest_{APP_ID}.acf"
            lines.append(f"  {lib}  {'[有本游戏]' if acf.is_file() else ''}")
    game = find_game_dir()
    lines.append(f"游戏目录: {game or '(未找到)'}")
    if game:
        lines.append(f"可执行文件: {game / EXE_NAME}")
    lines.append(f"进程运行中: {is_running()}")
    return "\n".join(lines)


if __name__ == "__main__":
    print(describe())
