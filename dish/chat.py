#!/usr/bin/env python3
"""在培养皿桌面里直接跟模型对话。

不自己加载模型——走 /exchange 通道，用的是 runner 已经加载好的那一个实例。
再加载一次要 4.4 GB 显存，8 GB 的卡直接爆。
"""
from __future__ import annotations

import json
import locale
import os
import sys
import time
from pathlib import Path

# 必须在 import readline 之前设 locale。
# 不设的话 readline 按单字节算光标：一个中文占 3 字节、显示宽 2 列，
# 退格键就删不干净——能打出来但删不掉（2026-08-19 实测）。
try:
    locale.setlocale(locale.LC_ALL, "")
except locale.Error:
    try:
        locale.setlocale(locale.LC_ALL, "zh_CN.UTF-8")
    except locale.Error:
        pass

try:
    import readline  # 让 input() 支持退格、方向键、历史回溯
    HIST = Path.home() / ".dish_chat_history"
    try:
        readline.read_history_file(HIST)
    except OSError:
        pass
    readline.set_history_length(500)
except ImportError:
    readline = None
    HIST = None

EX = Path(os.environ.get("DISH_EXCHANGE", "/exchange"))
INBOX, OUTBOX = EX / "inbox", EX / "outbox"

C_DIM, C_Q, C_A, C_WARN, C_END = "\033[90m", "\033[94m", "\033[92m", "\033[93m", "\033[0m"


def backend_now() -> str:
    try:
        return json.loads((EX / "config.json").read_text(encoding="utf-8")).get("backend", "?")
    except Exception:
        return "?"


def ask(prompt: str, timeout: int = 600) -> dict:
    tid = f"desk{int(time.time() * 1000)}"
    tmp = INBOX / f"{tid}.tmp"
    tmp.write_text(json.dumps({"kind": "generate", "prompt": prompt, "id": tid},
                              ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, INBOX / f"{tid}.json")

    out = OUTBOX / f"{tid}.json"
    t0 = time.time()
    dots = 0
    while time.time() - t0 < timeout:
        if out.exists():
            try:
                res = json.loads(out.read_text(encoding="utf-8"))
                out.unlink(missing_ok=True)
                print("\r" + " " * 40 + "\r", end="")
                return res
            except Exception:
                time.sleep(0.3)
        dots = (dots + 1) % 4
        print(f"\r{C_DIM}思考中{'.' * dots}{' ' * 3}{C_END}", end="", flush=True)
        time.sleep(0.5)
    print("\r" + " " * 40 + "\r", end="")
    return {"ok": False, "error": f"{timeout} 秒没等到回应"}


def save_history() -> None:
    if readline and HIST:
        try:
            readline.write_history_file(HIST)
        except OSError:
            pass


def main() -> None:
    print(f"{C_Q}培养皿对话{C_END}  {C_DIM}后端 = {backend_now()}{C_END}")
    print(f"{C_DIM}这里问的每一句都会进账本，跟面板上问是同一个模型实例。{C_END}")
    print(f"{C_DIM}上下方向键翻历史 · 退出：exit 或 Ctrl+C{C_END}\n")

    while True:
        try:
            q = input(f"{C_Q}你 > {C_END}").strip()
        except (EOFError, KeyboardInterrupt):
            save_history()
            print("\n再见")
            return
        if not q:
            continue
        if q.lower() in ("exit", "quit", "q", "退出"):
            save_history()
            print("再见")
            return

        t0 = time.time()
        r = ask(q)
        if r.get("ok"):
            print(f"{C_A}模型 >{C_END} {r.get('output', '').strip()}")
            print(f"{C_DIM}      [{r.get('backend', '?')} · {time.time() - t0:.1f}s]{C_END}\n")
        else:
            print(f"{C_WARN}出错：{r.get('error')}{C_END}\n")


if __name__ == "__main__":
    main()
