"""成交桌面通知（macOS）。

通知通道优先级：

1. terminal-notifier（独立 bundle id；若系统拒绝权限会自动跳过）
2. Tkinter 右上角浮层（无系统通知权限依赖，10 秒自动消失）——默认回退
3. 系统提示音 + 语音播报（视觉通道全挂时的兜底，至少能听见）
4. AppleScript display dialog（居中模态框，仅强制 dialog 模式使用）
5. osascript display notification（非模态，但后台进程可能被系统静默丢弃）

环境变量：
- SAYU_PAPER_NOTIFY=0 关闭全部通知
- SAYU_PAPER_NOTIFY_MODE=auto|toast|dialog|notification|sound
  auto（默认）= terminal-notifier -> 右上角 toast -> 提示音兜底
  toast        = 只弹右上角浮层
  dialog       = 只弹居中对话框
  notification = terminal-notifier -> osascript 通知（不弹浮层）
  sound        = 只放提示音 + 语音

每次尝试都会追加一行到 logs/notify.log（时间 / 通道 / 成败 / 细节），
排查「弹窗没出现」时先看这个文件。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Sequence

from .config import LOG_DIR, TZ

LOG_PATH = LOG_DIR / "notify.log"


def _mode() -> str:
    return os.environ.get("SAYU_PAPER_NOTIFY_MODE", "auto").strip().lower()


def enabled() -> bool:
    if os.environ.get("SAYU_PAPER_NOTIFY", "1").strip().lower() in ("0", "false", "no", "off"):
        return False
    return _mode() != "off"


def _log(channel: str, ok: bool, detail: str = "") -> None:
    """把每次通道尝试写进 logs/notify.log；失败原因是最有价值的信息。"""
    stamp = datetime.now(TZ).isoformat(timespec="seconds")
    line = f"{stamp}\t{channel}\t{'ok' if ok else 'fail'}\t{detail.strip()[:300]}\n"
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


_NOISE = ("Keyboard Layouts", "TISFileInterrogator", "has been replaced by", "duplicate keyboard")

# 语音播报前清掉的符号：emoji、方向箭头、多余标点
_SPEECH_STRIP = "🟢🔴📈📉●○◆◇■□▲▼△▽—–·•"


def _speech_text(body: str, limit: int = 60) -> str:
    """把通知正文压成一句能听懂的中文。"""
    cleaned = body
    for ch in _SPEECH_STRIP:
        cleaned = cleaned.replace(ch, "")
    cleaned = cleaned.replace("\n", "，").replace("@", "，价格 ")
    # 括号里的已实现盈亏念出来没意义，去掉
    cleaned = re.sub(r"（[^）]*）", "", cleaned)
    cleaned = re.sub(r"[（）()]", "", cleaned)
    cleaned = " ".join(cleaned.split())
    cleaned = re.sub(r"\s*，\s*", "，", cleaned)
    cleaned = cleaned.strip("， ")
    return cleaned[:limit] or "模拟盘有新的成交"


def _clean(stderr: bytes | str) -> str:
    """过滤 macOS 输入法/文字服务的噪声，只留真正的错误。"""
    text = stderr.decode("utf-8", "replace") if isinstance(stderr, bytes) else str(stderr)
    lines = [ln.strip() for ln in text.splitlines()]
    kept = [ln for ln in lines if ln and not any(n in ln for n in _NOISE)]
    return " / ".join(kept)


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _terminal_notifier(title: str, subtitle: str, body: str) -> bool:
    notifier = shutil.which("terminal-notifier")
    if not notifier:
        _log("terminal-notifier", False, "未安装")
        return False
    try:
        result = subprocess.run(
            [
                notifier,
                "-title", title,
                "-subtitle", subtitle,
                "-message", body,
                "-sound", "Glass",
                "-group", "sayu-paper",
            ],
            capture_output=True,
            timeout=8,
            check=False,
        )
        stderr = _clean(result.stderr or b"")
        ok = result.returncode == 0
        detail = "ok" if ok else f"exit={result.returncode} {stderr}"
        if not ok and "turned off" in stderr:
            detail += "｜需在 系统设置 > 通知 里允许 terminal-notifier，或 tccutil reset UserNotification fr.julienxx.oss.terminal-notifier"
        _log("terminal-notifier", ok, detail)
        return ok
    except Exception as exc:  # noqa: BLE001
        _log("terminal-notifier", False, f"{type(exc).__name__}: {exc}")
        return False


def _notification(title: str, subtitle: str, body: str) -> bool:
    script = (
        f'display notification "{_escape(body)}" '
        f'with title "{_escape(title)}" subtitle "{_escape(subtitle)}" sound name "Glass"'
    )
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            timeout=8,
            check=False,
        )
        ok = result.returncode == 0
        _log("osascript-notification", ok, "" if ok else _clean(result.stderr or b""))
        return ok
    except Exception as exc:  # noqa: BLE001
        _log("osascript-notification", False, f"{type(exc).__name__}: {exc}")
        return False


def _toast(title: str, subtitle: str, body: str, seconds: int = 10) -> bool:
    """在右上角弹一个 Tkinter 浮层；独立进程，不阻塞交易主流程。"""
    python = sys.executable or shutil.which("python3.12")
    if not python:
        _log("toast", False, "找不到 python 解释器")
        return False
    root = Path(__file__).resolve().parent.parent
    try:
        subprocess.Popen(
            [python, "-m", "papertrader.toast", title, subtitle, body, str(seconds)],
            cwd=str(root),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        _log("toast", True, f"已拉起浮层进程（{seconds}s）")
        return True
    except Exception as exc:  # noqa: BLE001
        _log("toast", False, f"{type(exc).__name__}: {exc}")
        return False


def _sound(body: str, seconds: int = 10) -> bool:
    """视觉通道全挂时至少让你听见：系统提示音 + 语音播报。

    播报内容做清洗：去掉 emoji 与换行（say 念 🟢 会念成"绿色圆形"，很怪），
    只保留「买入 600276 恒瑞医药 100股」这类能听懂的部分。
    """
    played = False
    try:
        subprocess.run(
            ["afplay", "/System/Library/Sounds/Glass.aiff"],
            capture_output=True, timeout=6, check=False,
        )
        played = True
    except Exception:  # noqa: BLE001
        pass
    spoken = False
    speak = shutil.which("say")
    if speak:
        try:
            speech = _speech_text(body)
            subprocess.Popen([speak, speech], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            spoken = True
        except Exception:  # noqa: BLE001
            pass
    _log("sound", played or spoken, f"chime={played} say={spoken}")
    return played or spoken


def _dialog(title: str, subtitle: str, body: str, seconds: int = 12) -> bool:
    message = f"{subtitle}\n\n{body}"
    script = (
        f'display dialog "{_escape(message)}" with title "{_escape(title)}" '
        f'buttons {{"知道了"}} default button 1 giving up after {int(seconds)}'
    )
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            timeout=seconds + 5,
            check=False,
        )
        ok = result.returncode == 0
        _log("dialog", ok, "" if ok else _clean(result.stderr or b""))
        return ok
    except Exception as exc:  # noqa: BLE001
        _log("dialog", False, f"{type(exc).__name__}: {exc}")
        return False


def send(title: str, subtitle: str, body: str, *, audio_fallback: bool = True) -> bool:
    if not enabled():
        return False
    if sys.platform != "darwin":
        _log("skip", False, f"非 macOS：{sys.platform}")
        return False
    mode = _mode()
    if mode == "sound":
        return _sound(body)
    if mode in ("auto", "toast"):
        if mode == "auto" and _terminal_notifier(title, subtitle, body):
            return True
        toast_ok = _toast(title, subtitle, body)
        # Tk 浮层在某些沙箱/远程桌面环境里 mapped=1 却不上屏（实测会静默失败），
        # 所以 auto 模式总配一声提示音 + 语音，保证至少能被听见。
        if audio_fallback:
            sound_ok = _sound(body)
            return toast_ok or sound_ok
        return toast_ok
    if mode == "notification":
        if _terminal_notifier(title, subtitle, body):
            return True
        return _notification(title, subtitle, body)
    if mode == "dialog":
        return _dialog(title, subtitle, body)
    return False


def notify_fills(trades: Sequence[dict], account_name: str) -> None:
    """一轮有多笔成交时合并成一条通知，避免连续弹窗。"""
    if not trades:
        return
    lines: list[str] = []
    for t in trades[:4]:
        side = "买入" if t["side"] == "buy" else "卖出"
        emoji = "🟢" if t["side"] == "buy" else "🔴"
        name = str(t.get("name") or "").strip()
        label = f"{t['code']} {name}".strip()
        line = f"{emoji} {side} {label} {t['qty']}股 @{t['price']:.2f}"
        if t.get("realized_pnl"):
            line += f"（{t['realized_pnl']:+.2f}）"
        lines.append(line)
    if len(trades) > 4:
        lines.append(f"…另有 {len(trades) - 4} 笔，详见监控页")
    send(
        title="模拟盘成交",
        subtitle=f"{account_name} · {len(trades)} 笔",
        body="\n".join(lines),
    )
