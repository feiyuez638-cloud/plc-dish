"""培养皿管家的采集、账本与快照。

管家跑在宿主侧（Windows），培养皿跑在 WSL2 的隔离容器里。
监控由本模块的后台线程持续做，MCP 工具只负责把最新缓存取走——
所以"随时监控"由采集线程保证，不依赖模型是否调用工具。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import threading
import time  # noqa: F401  dispatch 与 Collector 都用
from collections import deque
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config.json"
LOGS = ROOT / "logs"
SNAPS = ROOT / "snapshots"
LEDGER = ROOT / "logs" / "ledger.jsonl"
TRACE = ROOT / "logs" / "trace.jsonl"

for d in (LOGS, SNAPS):
    d.mkdir(parents=True, exist_ok=True)


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_config() -> dict:
    if CONFIG.exists():
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    return {}


def save_config(cfg: dict) -> None:
    """原子替换写入，产生新 inode。

    绝不能原地改写：快照用硬链接，原地写会把已有快照里的那一份一起改掉，
    回滚就成了摆设（2026-08-18 实测到这个坑）。
    """
    tmp = CONFIG.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG)


def _run(args: list[str], timeout: int = 20) -> tuple[int, str]:
    """跑一条命令，返回 (退出码, 合并输出)。超时不抛异常，返回 -1。"""
    try:
        p = subprocess.run(args, capture_output=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return -1, "timeout"
    except FileNotFoundError:
        return -2, "not found: " + args[0]


def wsl(distro: str, cmd: str, timeout: int = 20) -> tuple[int, str]:
    """在指定 WSL 发行版里跑一条 shell 命令。

    wsl.exe 会往 stderr 写自己的警告（"检测到 localhost 代理配置…"），
    而且是 UTF-16，混进结果里会把字段解析带偏——所以这里统一清掉空字节
    并滤掉 wsl 自身的输出行，只留命令真正的输出。
    """
    rc, txt = _run(["wsl.exe", "-d", distro, "--", "bash", "-lc", cmd], timeout)
    txt = txt.replace("\x00", "")
    lines = [ln for ln in txt.splitlines()
             if ln.strip() and not ln.lstrip().startswith("wsl:")]
    return rc, "\n".join(lines)


# --------------------------------------------------------------------------
# 隔离模式。两种都能用，但强度不同——如实标注，不拿弱的冒充强的
# --------------------------------------------------------------------------
ISOLATION_NOTE = {
    "process": {
        "mode": "process",
        "kernel_isolated": False,
        "network_isolated": "未强制",
        "保证": ["语料只读挂载（文件权限）", "投喂全部登记进账本", "推理逐条留痕"],
        "不保证": ["培养皿进程主动联网时无法从内核层面阻断",
                   "培养皿进程能读到宿主上它有权限的其他文件"],
        "适用": "自己验证阶段够用——里面跑的是你自己挑的模型，不是敌人",
        "升级": "vmcompute 修好后把 config.isolation 改成 container，代码不用动",
    },
    "container": {
        "mode": "container",
        "kernel_isolated": True,
        "network_isolated": "--network none 强制",
        "保证": ["内核级隔离", "网络从容器配置层面切断", "语料只读挂载"],
        "适用": "交付给企业时，客户问「凭什么说它没碰过我的数据」要拿它当证明",
    },
}

PIDFILE = ROOT / "logs" / "runner.pid"


def _pid_alive(pid: int) -> bool:
    rc, txt = _run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], 10)
    return rc == 0 and str(pid) in txt


def _collect_process(cfg: dict) -> dict:
    """进程模式下培养皿的状态。判据是 PID 文件里的进程还活着没有。"""
    if not PIDFILE.exists():
        return {"state": "absent", "note": "培养皿未启动"}
    try:
        pid = int(PIDFILE.read_text(encoding="utf-8").strip())
    except Exception:
        return {"state": "absent", "note": "PID 文件损坏"}
    if _pid_alive(pid):
        return {"state": "running", "pid": pid, "isolated": False,
                "note": "进程模式：无内核隔离，隔离保证见 isolation 字段"}
    return {"state": "exited", "pid": pid, "note": "进程已退出，PID 文件是陈的"}


def runner_start(cfg: dict) -> dict:
    """起培养皿进程。已经在跑就不重复起。"""
    cur = _collect_process(cfg)
    if cur.get("state") == "running":
        return {"ok": True, "already_running": True, "pid": cur["pid"]}

    py = ROOT / ".venv" / "Scripts" / "python.exe"
    runner = ROOT / "dish" / "runner.py"
    if not py.exists() or not runner.exists():
        return {"ok": False, "error": f"缺文件: {py if not py.exists() else runner}"}

    (ROOT / "exchange" / "inbox").mkdir(parents=True, exist_ok=True)
    (ROOT / "exchange" / "outbox").mkdir(parents=True, exist_ok=True)
    exchange_sync_config()

    env = dict(os.environ)
    env.update({"DISH_EXCHANGE": str(ROOT / "exchange"),
                "DISH_CORPUS": str(ROOT / "data" / "corpus"),
                "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
    logf = (LOGS / "runner.log").open("a", encoding="utf-8")
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    p = subprocess.Popen([str(py), str(runner)], stdout=logf, stderr=logf,
                         env=env, cwd=str(ROOT), creationflags=flags)
    PIDFILE.write_text(str(p.pid), encoding="utf-8")
    ledger_append({"kind": "power", "action": "start", "mode": "process", "pid": p.pid})
    return {"ok": True, "pid": p.pid, "log": str(LOGS / "runner.log")}


def runner_stop() -> dict:
    if not PIDFILE.exists():
        return {"ok": True, "note": "本来就没在跑"}
    try:
        pid = int(PIDFILE.read_text(encoding="utf-8").strip())
    except Exception:
        PIDFILE.unlink(missing_ok=True)
        return {"ok": True, "note": "PID 文件损坏，已清理"}
    rc, txt = _run(["taskkill", "/PID", str(pid), "/F"], 15)
    PIDFILE.unlink(missing_ok=True)
    ledger_append({"kind": "power", "action": "stop", "mode": "process", "pid": pid, "rc": rc})
    return {"ok": rc == 0, "pid": pid, "output": txt.strip()[:200]}


# --------------------------------------------------------------------------
# 采集：后台线程持续写 Collector.snap，工具调用时直接读缓存
# --------------------------------------------------------------------------
class Collector:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.snap: dict = {"ts": None, "note": "首轮采集尚未完成"}
        self.log = deque(maxlen=2000)
        self._stop = threading.Event()
        self._ready = threading.Event()   # 首轮采完才置位
        self._lock = threading.Lock()
        self._t: threading.Thread | None = None

    def start(self) -> None:
        if self._t and self._t.is_alive():
            return
        # 必须清掉停止标志：stop() 之后线程会退出，但标志还留着，
        # 不清的话新线程一进循环就立刻退出，看起来像"开关坏了"
        self._stop.clear()
        self._ready.clear()
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()

    def stop(self) -> None:
        self._stop.set()

    def running(self) -> bool:
        return bool(self._t and self._t.is_alive() and not self._stop.is_set())

    def _loop(self) -> None:
        interval = float(self.cfg.get("collect_interval_sec", 10))
        while not self._stop.is_set():
            try:
                s = self._collect()
            except Exception as e:  # 采集永不致命，坏了记一条继续
                s = {"ts": now(), "error": repr(e)[:300]}
            with self._lock:
                self.snap = s
                self.log.append({"ts": s.get("ts"), "gpu": s.get("gpu"),
                                 "dish": s.get("dish", {}).get("state")})
            self._ready.set()
            self._stop.wait(interval)

    def _collect(self) -> dict:
        cfg = self.cfg
        out: dict = {"ts": now()}

        # GPU 两种隔离模式都要采
        rc, txt = _run(["nvidia-smi",
                        "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu",
                        "--format=csv,noheader,nounits"], 10)
        if rc == 0 and txt.strip():
            f = [x.strip() for x in txt.strip().splitlines()[0].split(",")]
            if len(f) >= 4:
                out["gpu"] = {"util_pct": f[0], "mem_used_mb": f[1],
                              "mem_total_mb": f[2], "temp_c": f[3]}
        else:
            out["gpu"] = {"error": txt.strip()[:120]}

        if cfg.get("isolation", "process") == "process":
            out["isolation"] = ISOLATION_NOTE["process"]
            out["dish"] = _collect_process(cfg)
            return out

        out["isolation"] = ISOLATION_NOTE["container"]
        out.update(self._collect_container(cfg))
        return out

    def _collect_container(self, cfg: dict) -> dict:
        distro = cfg.get("distro", "Ubuntu-24.04")
        out: dict = {}

        # 发行版是否在跑
        rc, txt = _run(["wsl.exe", "-l", "-v"], 10)
        distro_up = False
        if rc == 0:
            clean = txt.replace("\x00", "")
            for line in clean.splitlines():
                if distro in line:
                    distro_up = "Running" in line
        out["distro"] = {"name": distro, "running": distro_up}

        # 网段是不是 internal（有 IP 但没有到外网的路由）
        netname = cfg.get("network_name", "dishnet")
        rc, txt = wsl(distro,
                      f"docker network inspect -f {{{{.Internal}}}} {netname} 2>/dev/null", 15)
        out["internal_net"] = (rc == 0 and txt.strip().lower().startswith("true"))

        # 培养皿容器状态
        dish = {"state": "distro-down"}
        if distro_up:
            name = cfg.get("container", "dish")
            # 分隔符不能用 |，它经 bash -lc 会被当成管道符，
            # 结果永远解析不出状态（2026-08-18 实测：容器在跑却报 absent）
            rc, txt = wsl(distro,
                          f"docker inspect -f {{{{.State.Status}}}}__{{{{.HostConfig.NetworkMode}}}} {name} 2>/dev/null",
                          15)
            if rc == 0 and "__" in txt:
                st, net = txt.strip().split("__", 1)
                dish = {"state": st.strip(), "network": net.strip(),
                        "isolated": net.strip() == "none"}
            else:
                dish = {"state": "absent"}
        out["dish"] = dish
        return out

    def latest(self, wait: float = 0) -> dict:
        """取最新快照。wait>0 时等首轮采集完成，避免刚挂上就拿到一片 null。"""
        if wait and not self._ready.is_set():
            self._ready.wait(wait)
        with self._lock:
            return dict(self.snap)

    def history(self, n: int = 50) -> list:
        with self._lock:
            return list(self.log)[-n:]


# --------------------------------------------------------------------------
# 投喂账本：进培养皿的每一份数据都留痕，这是"增量真空"的唯一证据
# --------------------------------------------------------------------------
def _sha256(p: Path, cap: int = 64 << 20) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        read = 0
        while chunk := f.read(1 << 20):
            h.update(chunk)
            read += len(chunk)
            if read >= cap:
                h.update(b"__truncated__")
                break
    return h.hexdigest()[:16]


def ledger_append(entry: dict) -> None:
    entry["ts"] = now()
    with LEDGER.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def ledger_read(n: int = 50, kind: str | None = None) -> list:
    if not LEDGER.exists():
        return []
    rows = []
    for line in LEDGER.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except Exception:
            continue
        if kind and r.get("kind") != kind:
            continue
        rows.append(r)
    return rows[-n:]


def feed(src: str, note: str = "") -> dict:
    """把一份数据登记进账本并复制到投喂区。不登记就进不去培养皿。"""
    p = Path(src)
    if not p.exists():
        return {"ok": False, "error": f"路径不存在: {src}"}
    cfg = load_config()
    inbox = ROOT / "data" / "corpus"
    inbox.mkdir(parents=True, exist_ok=True)

    files = [p] if p.is_file() else [x for x in p.rglob("*") if x.is_file()]
    logged = []
    for f in files:
        digest = _sha256(f)
        dest = inbox / f"{digest}_{f.name}"
        if not dest.exists():
            shutil.copy2(f, dest)
        rec = {"kind": "feed", "src": str(f), "sha": digest,
               "bytes": f.stat().st_size, "dest": dest.name, "note": note}
        ledger_append(rec)
        logged.append(rec)
    return {"ok": True, "count": len(logged), "corpus_dir": str(inbox),
            "domain": cfg.get("domain")}


# --------------------------------------------------------------------------
# 快照：目录级硬链接快照。回滚必须便宜，贵了就没人用
# --------------------------------------------------------------------------
def _snap_file(s: Path, d: Path, copy_below: int) -> None:
    """小文件复制，大文件硬链接。

    硬链接省空间，但只在写入方"写临时文件再替换"时才安全；
    谁要是原地改写（config、日志、某些框架存 checkpoint），
    链过去的快照会被一起改掉。所以小文件一律实拷，不赌。
    """
    d.parent.mkdir(parents=True, exist_ok=True)
    if s.stat().st_size <= copy_below:
        shutil.copy2(s, d)
        return
    try:
        os.link(s, d)
    except OSError:
        shutil.copy2(s, d)


def _snap_tree(src: Path, dst: Path, copy_below: int) -> int:
    n = 0
    for s in src.rglob("*"):
        d = dst / s.relative_to(src)
        if s.is_dir():
            d.mkdir(parents=True, exist_ok=True)
        else:
            _snap_file(s, d, copy_below)
            n += 1
    return n


def snapshot(tag: str = "") -> dict:
    cfg = load_config()
    targets = cfg.get("snapshot_targets", ["data", "evalset", "config.json"])
    copy_below = int(cfg.get("snapshot_copy_below_mb", 8)) << 20
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = f"{stamp}{('-' + tag) if tag else ''}"
    base = SNAPS / name
    total = 0
    for t in targets:
        src = ROOT / t
        if not src.exists():
            continue
        if src.is_file():
            base.mkdir(parents=True, exist_ok=True)
            _snap_file(src, base / src.name, copy_below)
            total += 1
        else:
            total += _snap_tree(src, base / t, copy_below)
    ledger_append({"kind": "snapshot", "name": name, "files": total})
    return {"ok": True, "name": name, "files": total, "path": str(base)}


def snapshot_list() -> list:
    if not SNAPS.exists():
        return []
    return sorted(p.name for p in SNAPS.iterdir() if p.is_dir())


def prune_auto_snapshots(keep: int = 10) -> dict:
    """只保留最近 keep 个自动保险快照，手动快照一个不动。

    每次回滚/批准动作都会自动打一个 pre-* 快照当保险，这是对的，
    但不清理的话它们会无限堆积——实测两天就攒了 40 个，
    把真正想回的那几个手动快照挤出了列表。
    """
    auto = sorted(n for n in snapshot_list() if "-pre-" in n)
    dead = auto[:-keep] if len(auto) > keep else []
    for n in dead:
        shutil.rmtree(SNAPS / n, ignore_errors=True)
    if dead:
        ledger_append({"kind": "prune", "removed": len(dead), "kept_auto": min(len(auto), keep)})
    return {"ok": True, "removed": len(dead), "auto_left": len(auto) - len(dead),
            "manual": len([n for n in snapshot_list() if "-pre-" not in n])}


def rollback(name: str) -> dict:
    base = SNAPS / name
    if not base.is_dir():
        return {"ok": False, "error": f"快照不存在: {name}", "available": snapshot_list()[-10:]}
    # 回滚前先给现状留一份，回滚本身也要可逆
    pre = snapshot(tag="pre-rollback")
    restored = 0
    for item in base.iterdir():
        dst = ROOT / item.name
        if item.is_file():
            # 快照是硬链接，直接 copy 会撞 SameFileError；
            # 先解链再复制，快照那一份由 pre-rollback 的引用保住
            dst.unlink(missing_ok=True)
            shutil.copy2(item, dst)
            restored += 1
        else:
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(item, dst)
            restored += sum(1 for _ in dst.rglob("*") if _.is_file())
    ledger_append({"kind": "rollback", "to": name, "files": restored,
                   "safety_snapshot": pre["name"]})
    prune_auto_snapshots()   # 保险快照攒够就清，别让它挤掉手动快照
    return {"ok": True, "rolled_back_to": name, "files": restored,
            "safety_snapshot": pre["name"]}


# --------------------------------------------------------------------------
# 推理留痕与评测
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# 待确认队列：落盘而不是放进程内存
# 管家(MCP) 和网页面板是两个进程，只有共享这个文件，
# 你在网页上点的批准我才看得见，我挂起的动作你才点得到
# --------------------------------------------------------------------------
PENDING_FILE = ROOT / "logs" / "pending.json"


def pending_all() -> dict:
    if not PENDING_FILE.exists():
        return {}
    try:
        return json.loads(PENDING_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _pending_save(d: dict) -> None:
    tmp = PENDING_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, PENDING_FILE)


def pending_add(action: str, payload: dict, why: str, who: str = "keeper") -> str:
    d = pending_all()
    key = f"{action}-{int(time.time() * 1000)}"
    d[key] = {"action": action, "payload": payload, "why": why,
              "who": who, "ts": now()}
    _pending_save(d)
    return key


def pending_pop(key: str) -> dict | None:
    d = pending_all()
    item = d.pop(key, None)
    if item is not None:
        _pending_save(d)
    return item


def apply_action(act: str, pl: dict) -> dict:
    """真正执行一个已获批准的动作。管家和面板走同一条路径。"""
    snapshot(tag=f"pre-{act}")
    cfg = load_config()

    if act == "config_set":
        raw = pl["value"]
        try:
            cfg[pl["key"]] = json.loads(raw)
        except Exception:
            cfg[pl["key"]] = raw
        save_config(cfg)
        ledger_append({"kind": "config_set", "key": pl["key"], "value": cfg[pl["key"]]})
        return {"ok": True, "applied": act, "key": pl["key"], "value": cfg[pl["key"]]}

    if act == "load_model":
        cfg["model_path"] = pl["path"]
        save_config(cfg)
        exchange_sync_config()
        ledger_append({"kind": "load_model", "path": pl["path"]})
        return {"ok": True, "applied": act, "model_path": pl["path"],
                "提醒": "换模型后旧评测分不可比，建议重跑评测建立新基线"}

    if act == "power":
        if cfg.get("isolation", "process") == "process":
            r = runner_start(cfg) if pl["action"] == "start" else runner_stop()
            return {"applied": act, "mode": "process", **r}
        distro = cfg.get("distro", "Ubuntu-24.04")
        name = cfg.get("container", "dish")
        rc, txt = wsl(distro, f"docker {pl['action']} {name}", 60)
        ledger_append({"kind": "power", "action": pl["action"], "rc": rc})
        return {"ok": rc == 0, "applied": act, "mode": "container",
                "rc": rc, "output": txt.strip()[:400]}

    return {"ok": False, "error": f"未知动作: {act}"}


def trace_append(prompt: str, output: str, reasoning: str = "", meta: dict | None = None) -> dict:
    rec = {"ts": now(), "prompt": prompt[:4000], "output": output[:8000],
           "reasoning": reasoning[:8000], "meta": meta or {}}
    with TRACE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return {"ok": True, "traced": True}


def trace_read(n: int = 10) -> list:
    if not TRACE.exists():
        return []
    lines = TRACE.read_text(encoding="utf-8").splitlines()[-n:]
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


# --------------------------------------------------------------------------
# 与培养皿的唯一通道：挂载目录。培养皿断网，没有端口也没有反向连接
# --------------------------------------------------------------------------
EXCHANGE = ROOT / "exchange"
INBOX = EXCHANGE / "inbox"
OUTBOX = EXCHANGE / "outbox"


def sync_lessons_for_dish() -> Path:
    """把错题本同步到容器能读到的地方（只读挂载 /lessons）。

    容器不能写它——错题是管家判定的，培养皿自己不能给自己改错题本，
    否则这份记录就不能当证据了。
    """
    d = ROOT / "lessons"
    d.mkdir(parents=True, exist_ok=True)
    dst = d / "lessons.jsonl"
    src = LESSONS
    tmp = dst.with_suffix(".jsonl.tmp")
    tmp.write_text(src.read_text(encoding="utf-8") if src.exists() else "",
                   encoding="utf-8")
    os.replace(tmp, dst)
    return dst


def exchange_sync_config() -> Path:
    """把培养皿需要的配置投进交换区（后端类型、模型路径）。"""
    cfg = load_config()
    INBOX.mkdir(parents=True, exist_ok=True)
    OUTBOX.mkdir(parents=True, exist_ok=True)
    p = EXCHANGE / "config.json"
    payload = {"backend": cfg.get("backend", "echo"),
               "model_path": cfg.get("model_path", "")}
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    return p


def dispatch(task: dict, timeout: int = 120) -> dict:
    """派一个任务给培养皿并等结果。超时返回未完成，不假装成功。"""
    exchange_sync_config()
    sync_lessons_for_dish()
    tid = task.get("id") or f"t{int(time.time() * 1000)}"
    task["id"] = tid
    tmp = INBOX / f"{tid}.tmp"
    tmp.write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, INBOX / f"{tid}.json")

    out = OUTBOX / f"{tid}.json"
    deadline = time.time() + timeout
    while time.time() < deadline:
        if out.exists():
            try:
                res = json.loads(out.read_text(encoding="utf-8"))
                out.unlink(missing_ok=True)
                return res
            except Exception:
                time.sleep(0.3)
        time.sleep(0.5)
    return {"ok": False, "error": f"培养皿在 {timeout}s 内没有返回",
            "task_id": tid,
            "提示": "确认容器在跑：dish_status 应显示 state=running"}


def score(results: list) -> dict:
    """按关键词覆盖率打分。

    没有 keywords 的题**不计入分数**，只统计数量——
    宁可说"这题没法自动评"，也不要凑一个看起来漂亮的分数。
    真正的能力判断最终要靠人工或 LLM 评审，这里只做可复现的粗筛。
    """
    scored, skipped, detail = [], 0, []
    for r in results:
        kws = r.get("keywords") or []
        out = (r.get("output") or "")
        if not kws:
            skipped += 1
            detail.append({"id": r.get("id"), "score": None, "note": "题目未标 keywords，不计分"})
            continue
        hit = [k for k in kws if k.lower() in out.lower()]
        s = len(hit) / len(kws)
        scored.append(s)
        detail.append({"id": r.get("id"), "category": r.get("category"),
                       "score": round(s, 3), "hit": hit,
                       "miss": [k for k in kws if k not in hit]})
    return {"scored_items": len(scored), "unscorable_items": skipped,
            "mean_score": round(sum(scored) / len(scored), 3) if scored else None,
            "detail": detail}


# --------------------------------------------------------------------------
# 奖惩与错题本
#
# 先把话说清楚：打分**不会**改变模型权重，模型不会因为被扣分就变聪明。
# 真正让它"记住"只有两条路——
#   改权重：微调。慢、要数据、要显存，效果持久。
#   改上下文：错题本 + 检索注入。立刻生效，但只在检索命中时有用。
# 这里做的是后者。所以这套东西的诚实说法是"带记忆的提示"，
# 不是"训练"。那孩子视频里的等级和积分缺的就是这一环：
# 分数变了，但模型的行为一点没变。
# --------------------------------------------------------------------------
REWARDS = ROOT / "logs" / "rewards.jsonl"
LESSONS = ROOT / "data" / "lessons.jsonl"
LESSON_THRESHOLD = 0.5      # 低于这个分就进错题本


def reward_append(item_id: str, score: float, source: str = "auto",
                  question: str = "", answer: str = "", gold: str = "",
                  category: str = "", note: str = "") -> dict:
    """记一次奖惩。score 用 0~1，0.5 以下算惩罚。"""
    rec = {"ts": now(), "id": item_id, "score": round(float(score), 3),
           "source": source, "category": category,
           "verdict": "奖励" if score >= LESSON_THRESHOLD else "惩罚",
           "question": question[:500], "answer": answer[:1500],
           "gold": gold[:1500], "note": note}
    with REWARDS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    if score < LESSON_THRESHOLD and question and gold:
        lesson_add(question, gold, item_id, score, category)
    return rec


def reward_read(n: int = 500) -> list:
    if not REWARDS.exists():
        return []
    out = []
    for line in REWARDS.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out[-n:]


def lesson_add(question: str, gold: str, item_id: str = "",
               score: float = 0.0, category: str = "") -> dict:
    """错题进本子。同一题重复答错只更新次数，不重复堆。"""
    lessons = lesson_all()
    key = (item_id or question)[:200]
    for L in lessons:
        if L.get("key") == key:
            L["miss_count"] = L.get("miss_count", 1) + 1
            L["last_score"] = round(float(score), 3)
            L["last_ts"] = now()
            _lessons_save(lessons)
            return L
    rec = {"key": key, "id": item_id, "category": category,
           "question": question[:500], "gold": gold[:1500],
           "miss_count": 1, "last_score": round(float(score), 3),
           "first_ts": now(), "last_ts": now()}
    lessons.append(rec)
    _lessons_save(lessons)
    ledger_append({"kind": "lesson", "id": item_id or key[:40],
                   "score": round(float(score), 3), "total": len(lessons)})
    return rec


def lesson_all() -> list:
    if not LESSONS.exists():
        return []
    out = []
    for line in LESSONS.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def _lessons_save(lessons: list) -> None:
    tmp = LESSONS.with_suffix(".jsonl.tmp")
    tmp.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lessons) + "\n",
                   encoding="utf-8")
    os.replace(tmp, LESSONS)


def lesson_clear() -> dict:
    n = len(lesson_all())
    LESSONS.write_text("", encoding="utf-8")
    ledger_append({"kind": "lesson_clear", "removed": n})
    return {"ok": True, "removed": n}


def reward_stats() -> dict:
    """给图表用的汇总。"""
    rows = reward_read(5000)
    if not rows:
        return {"total": 0, "rewards": 0, "penalties": 0, "by_category": {},
                "timeline": [], "lessons": len(lesson_all())}

    by_cat: dict = {}
    for r in rows:
        c = r.get("category") or "未分类"
        d = by_cat.setdefault(c, {"n": 0, "sum": 0.0, "win": 0, "lose": 0})
        d["n"] += 1
        d["sum"] += r["score"]
        if r["score"] >= LESSON_THRESHOLD:
            d["win"] += 1
        else:
            d["lose"] += 1
    for c, d in by_cat.items():
        d["avg"] = round(d["sum"] / d["n"], 3)

    # 累计净分：奖励 +1、惩罚 -1，看趋势是往上还是往下
    cum, timeline = 0, []
    for r in rows[-200:]:
        cum += 1 if r["score"] >= LESSON_THRESHOLD else -1
        timeline.append({"ts": r["ts"], "score": r["score"], "cum": cum,
                         "id": r.get("id", ""), "category": r.get("category", "")})

    lessons = lesson_all()
    return {
        "total": len(rows),
        "rewards": sum(1 for r in rows if r["score"] >= LESSON_THRESHOLD),
        "penalties": sum(1 for r in rows if r["score"] < LESSON_THRESHOLD),
        "avg_score": round(sum(r["score"] for r in rows) / len(rows), 3),
        "by_category": by_cat,
        "timeline": timeline,
        "lessons": len(lessons),
        "top_misses": sorted(lessons, key=lambda x: -x.get("miss_count", 0))[:8],
    }


def evalset_load() -> list:
    cfg = load_config()
    p = ROOT / cfg.get("evalset", "evalset/plc.jsonl")
    if not p.exists():
        return []
    items = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        try:
            items.append(json.loads(line))
        except Exception:
            pass
    return items
