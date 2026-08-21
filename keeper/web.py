"""培养皿控制面板。

跟 MCP 管家共用同一个 core：同一份账本、同一个待确认队列、同一套快照。
所以你在网页上做的每一件事我都看得见，我挂起的每一个待确认动作你都点得到。

零依赖，只用标准库。启动：
    .venv\\Scripts\\python.exe keeper\\web.py
然后开 http://127.0.0.1:8848
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import core
import providers

HERE = Path(__file__).resolve().parent
PAGE = HERE / "panel.html"
PORT = 8848

CFG = core.load_config()
COL = core.Collector(CFG)
COL.start()


def eval_history() -> list:
    """从账本里翻出历次评测分，用来画趋势。"""
    out = []
    for r in core.ledger_read(500, kind="eval"):
        if r.get("mean_score") is not None:
            out.append({"ts": r.get("ts"), "score": r["mean_score"],
                        "backend": r.get("backend", "?")})
    return out


def _read_lines(path, start: int) -> tuple[list, int]:
    """从第 start 行起读，返回 (新行, 新的行号)。

    用行号当游标而不是文件偏移：写入方是"写临时文件再改名"，
    偏移量会在改名后失效，行号不会。
    """
    if not path.exists():
        return [], start
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return [], start
    out = []
    for raw in lines[start:]:
        raw = raw.strip()
        if not raw:
            continue
        try:
            out.append(json.loads(raw))
        except Exception:
            pass
    return out, len(lines)


def _fmt_ledger(r: dict) -> dict:
    """把账本记录翻成人话。动作流是给人看的，不是给机器看的。"""
    k = r.get("kind", "?")
    if k == "feed":
        return {"icon": "投喂", "title": f"登记 {r.get('dest', '')}",
                "detail": f"{r.get('bytes', 0)} 字节 · 哈希 {r.get('sha', '')}"}
    if k == "eval":
        s = r.get("mean_score")
        return {"icon": "评测", "title": f"跑完题库，均分 {s}",
                "detail": f"计分 {r.get('scored', 0)} 题 · 后端 {r.get('backend', '?')}"}
    if k == "snapshot":
        return {"icon": "快照", "title": f"打了快照 {r.get('name', '')}",
                "detail": f"{r.get('files', 0)} 个文件"}
    if k == "rollback":
        return {"icon": "回滚", "title": f"回滚到 {r.get('to', '')}",
                "detail": f"恢复 {r.get('files', 0)} 个文件 · 安全快照 {r.get('safety_snapshot', '')}"}
    if k == "power":
        return {"icon": "启停", "title": f"培养皿 {r.get('action', '')}",
                "detail": f"模式 {r.get('mode', '')} · 返回码 {r.get('rc', '-')}"}
    if k == "config_set":
        return {"icon": "配置", "title": f"改了 {r.get('key', '')}",
                "detail": f"新值 {r.get('value', '')}"}
    if k == "load_model":
        return {"icon": "换模型", "title": "换了底座模型",
                "detail": str(r.get("path", ""))}
    return {"icon": k, "title": k, "detail": json.dumps(
        {a: b for a, b in r.items() if a not in ("kind", "ts")}, ensure_ascii=False)[:200]}


def events_since(ledger_from: int, trace_from: int) -> dict:
    """增量取动作流。前端只要新的，不用每次全量刷。"""
    lrows, lnew = _read_lines(core.LEDGER, ledger_from)
    trows, tnew = _read_lines(core.TRACE, trace_from)

    evs = []
    for r in lrows:
        f = _fmt_ledger(r)
        evs.append({"ts": r.get("ts", ""), "source": "ledger", "kind": r.get("kind", ""),
                    **f})
    for t in trows:
        meta = t.get("meta") or {}
        evs.append({"ts": t.get("ts", ""), "source": "trace",
                    "kind": "eval_item" if meta.get("eval_id") else "ask",
                    "icon": "问答", "title": (t.get("prompt") or "")[:120],
                    "detail": (t.get("output") or "")[:600],
                    "backend": meta.get("backend", ""),
                    "eval_id": meta.get("eval_id", "")})
    evs.sort(key=lambda e: e.get("ts", ""))
    return {"events": evs, "ledger_at": lnew, "trace_at": tnew}


def snapshot_state() -> dict:
    cfg = core.load_config()
    snap = COL.latest(8)
    return {
        "ts": snap.get("ts"),
        "gpu": snap.get("gpu"),
        "dish": snap.get("dish"),
        "distro": snap.get("distro"),
        "isolation": snap.get("isolation"),
        "internal_net": snap.get("internal_net"),
        "config": {k: cfg.get(k) for k in
                   ("domain", "isolation", "backend", "model_path", "container", "distro")},
        "evalset_count": len(core.evalset_load()),
        "corpus_count": len(list((core.ROOT / "data" / "corpus").glob("*")))
        if (core.ROOT / "data" / "corpus").exists() else 0,
        "pending": core.pending_all(),
        "snapshots": core.snapshot_list()[-20:],
        "ledger": core.ledger_read(30),
        "trace": [
            {"ts": t.get("ts"), "prompt": t.get("prompt", "")[:200],
             "output": t.get("output", "")[:400], "meta": t.get("meta", {})}
            for t in core.trace_read(10)
        ],
        "eval_history": eval_history(),
        "keeper_running": COL.running(),
        "reward": core.reward_stats(),
    }


CORPUS = core.ROOT / "data" / "corpus"
TEXT_EXT = {".txt", ".md", ".json", ".jsonl", ".csv", ".xml", ".scl", ".awl",
            ".db", ".udt", ".yaml", ".yml", ".log", ".ini", ".cfg", ".py", ".sh"}


def _safe(rel: str) -> Path:
    """把相对路径解析到语料区内。任何往外跑的路径一律打回。

    这是唯一暴露给页面的文件入口，必须挡住 ../ 穿越。
    """
    p = (CORPUS / (rel or "")).resolve()
    if p != CORPUS.resolve() and CORPUS.resolve() not in p.parents:
        raise ValueError("越界路径")
    return p


def list_files(rel: str = "") -> dict:
    """列语料区里的文件。这就是培养皿 /corpus 看到的同一批东西。"""
    CORPUS.mkdir(parents=True, exist_ok=True)
    try:
        base = _safe(rel)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if not base.exists():
        return {"ok": False, "error": "路径不存在"}

    entries = []
    for p in sorted(base.iterdir(), key=lambda x: (x.is_file(), x.name.lower())):
        st = p.stat()
        entries.append({
            "name": p.name,
            "is_dir": p.is_dir(),
            "bytes": st.st_size if p.is_file() else None,
            "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
            "readable": p.suffix.lower() in TEXT_EXT,
            "rel": str(p.relative_to(CORPUS.resolve())).replace("\\", "/"),
        })
    total = sum(f.stat().st_size for f in CORPUS.rglob("*") if f.is_file())
    return {"ok": True, "cwd": rel, "entries": entries,
            "total_files": sum(1 for f in CORPUS.rglob("*") if f.is_file()),
            "total_bytes": total,
            "mount": "容器内挂载为 /corpus（只读）"}


def read_file(rel: str, limit: int = 200_000) -> dict:
    try:
        p = _safe(rel)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if not p.is_file():
        return {"ok": False, "error": "不是文件"}
    if p.suffix.lower() not in TEXT_EXT:
        return {"ok": False, "error": f"{p.suffix} 不是文本格式，面板只预览文本"}
    raw = p.read_bytes()[:limit]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("gbk", errors="replace")   # 博图导出常见 GBK
    return {"ok": True, "name": p.name, "bytes": p.stat().st_size,
            "truncated": p.stat().st_size > limit, "text": text}


def parse_multipart(body: bytes, content_type: str) -> list:
    """最小 multipart 解析：只取文件字段，返回 [(文件名, 内容)]。

    不用 cgi.FieldStorage —— 那个模块 3.13 已经移除，
    现在能跑不代表以后能跑。这里只解析上传需要的那部分，几十行够了。
    """
    if "boundary=" not in content_type:
        return []
    b = content_type.split("boundary=", 1)[1].strip().strip('"')
    sep = ("--" + b).encode()
    out = []
    for part in body.split(sep):
        if b"\r\n\r\n" not in part:
            continue
        head, data = part.split(b"\r\n\r\n", 1)
        # 文件名编码：浏览器按 RFC 7578 发 UTF-8，但命令行工具和
        # 博图导出的文件常是 GBK。硬解 UTF-8 会把中文名变成一串替换字符，
        # 模型后面就定位不到这个文件了
        try:
            h = head.decode("utf-8")
        except UnicodeDecodeError:
            h = head.decode("gbk", errors="replace")
        if "filename=" not in h:
            continue
        fn = h.split("filename=", 1)[1].split("\r\n", 1)[0].strip().strip('"')
        if not fn:
            continue
        data = data.rstrip(b"\r\n-")          # 去掉尾部分隔符残留
        if data.endswith(b"\r\n"):
            data = data[:-2]
        out.append((os.path.basename(fn.replace("\\", "/")), data))
    return out


def handle_upload(body: bytes, content_type: str) -> dict:
    """接收上传的文件，存进语料区并登记账本。

    落盘目录就是容器里只读挂载的 /corpus，所以上传完模型立刻能看到，
    不需要再搬一次。
    """
    files = parse_multipart(body, content_type)
    if not files:
        return {"ok": False, "error": "没有收到文件"}

    inbox = core.ROOT / "data" / "corpus"
    inbox.mkdir(parents=True, exist_ok=True)
    saved, total = [], 0
    for name, data in files:
        digest = hashlib.sha256(data).hexdigest()[:16]
        dest = inbox / f"{digest}_{name}"
        if not dest.exists():
            dest.write_bytes(data)
        core.ledger_append({"kind": "feed", "src": f"上传：{name}", "sha": digest,
                            "bytes": len(data), "dest": dest.name, "note": "面板上传"})
        saved.append(dest.name)
        total += len(data)
    return {"ok": True, "count": len(saved), "bytes": total,
            "files": saved[:20], "container_path": "/corpus"}


def do_action(name: str, body: dict) -> dict:
    """面板上的动作。自动可做的直接执行，需要确认的进队列——边界跟管家一致。"""
    if name == "ask":
        p = (body.get("prompt") or "").strip()
        if not p:
            return {"ok": False, "error": "问题是空的"}
        cfg = core.load_config()
        route = body.get("route") or cfg.get("answer_via", "dish")

        # 直连外部 API：问题不进培养皿，隔离被旁路。
        # 这条路留着是因为你要能随时对照，但它必须在账本里留下
        # "这一条不是培养皿答的"，否则评测分就掺了假。
        if route != "dish":
            r = providers.complete(p, provider=route, timeout=int(body.get("timeout", 120)))
            if r.get("ok"):
                core.trace_append(p, r["text"], "", {
                    "backend": route + ":" + r["model"], "from": "panel",
                    "isolated": False, "note": "直连外部 API，未经过培养皿",
                    "usage": r.get("usage", {}),
                })
                return {"ok": True, "output": r["text"],
                        "backend": route + ":" + r["model"],
                        "elapsed_sec": r["elapsed"], "isolated": False,
                        "usage": r.get("usage", {})}
            return r

        res = core.dispatch({"kind": "generate", "prompt": p}, int(body.get("timeout", 120)))
        if res.get("ok"):
            core.trace_append(p, res.get("output", ""), res.get("reasoning", ""),
                              {"backend": res.get("backend"), "from": "panel",
                               "isolated": True})
        return res

    if name == "reward":
        # 人工打分：面板上点赞/点踩
        try:
            sc = float(body.get("score", 0))
        except (TypeError, ValueError):
            return {"ok": False, "error": "分数不是数字"}
        r = core.reward_append(body.get("id", "manual"), max(0.0, min(1.0, sc)),
                               source="human", question=body.get("question", ""),
                               answer=body.get("answer", ""), gold=body.get("gold", ""),
                               category=body.get("category", ""), note=body.get("note", ""))
        return {"ok": True, **r}

    if name == "reward_stats":
        return {"ok": True, **core.reward_stats()}

    if name == "lessons":
        ls = core.lesson_all()
        return {"ok": True, "count": len(ls),
                "lessons": sorted(ls, key=lambda x: -x.get("miss_count", 0))[:50]}

    if name == "lesson_clear":
        return core.lesson_clear()

    if name == "provider_status":
        return {"ok": True, "providers": providers.status(),
                "answer_via": core.load_config().get("answer_via", "dish")}

    if name == "provider_ping":
        return providers.ping(body.get("provider", "deepseek"))

    if name == "provider_key":
        prov = body.get("provider", "")
        key = (body.get("key") or "").strip()
        if prov not in providers.PROVIDERS:
            return {"ok": False, "error": "不认识的 provider: " + str(prov)}
        if not key.startswith("sk-") or len(key) < 20:
            return {"ok": False, "error": "密钥格式不对"}
        providers.save_secret(prov, key)
        core.ledger_append({"kind": "provider_key", "provider": prov,
                            "key": providers.mask(key)})   # 只记掩码，不记明文
        return {"ok": True, "provider": prov, "key": providers.mask(key)}

    if name == "answer_via":
        want = body.get("route", "dish")
        if want != "dish" and want not in providers.PROVIDERS:
            return {"ok": False, "error": "不认识的路由: " + str(want)}
        if want != "dish" and not providers.get_key(want):
            return {"ok": False, "error": want + " 还没配密钥"}
        cfg = core.load_config()
        cfg["answer_via"] = want
        core.save_config(cfg)
        core.ledger_append({"kind": "answer_via", "route": want,
                            "isolated": want == "dish"})
        return {"ok": True, "route": want, "isolated": want == "dish",
                "warn": None if want == "dish"
                        else "隔离已旁路：这条路径下的问答不经过培养皿，不计入它的能力"}

    if name == "eval":
        items = core.evalset_load()
        try:
            lim = int(body.get("limit", 0) or 0)
        except (TypeError, ValueError):
            lim = 0
        if lim > 0:
            items = items[:lim]
        if not items:
            return {"ok": False, "error": "题库为空"}
        st = COL.latest(8).get("dish", {}).get("state")
        if st != "running":
            return {"ok": False, "error": f"培养皿没在跑（当前 {st}），先启动它"}
        res = core.dispatch({"kind": "eval", "items": items,
                             "use_lessons": bool(body.get("use_lessons"))},
                            int(body.get("timeout", 600)))
        if not res.get("ok"):
            return res
        sc = core.score(res.get("results", []))
        # 每题都记一次奖惩；低于阈值的自动进错题本，供下次检索注入
        bydet = {d.get("id"): d for d in sc.get("detail", [])}
        for r in res.get("results", []):
            d = bydet.get(r.get("id")) or {}
            if d.get("score") is None:
                continue
            core.reward_append(r.get("id", ""), d["score"], source="eval",
                               question=r.get("q", ""), answer=r.get("output", ""),
                               gold=r.get("gold", ""), category=r.get("category", ""))
        core.ledger_append({"kind": "eval", "backend": res.get("backend"),
                            "mean_score": sc["mean_score"], "scored": sc["scored_items"],
                            "unscorable": sc["unscorable_items"], "from": "panel",
                            "used_lessons": res.get("used_lessons", False)})
        for r in res.get("results", []):
            core.trace_append(r.get("q", ""), r.get("output", ""), r.get("reasoning", ""),
                              {"eval_id": r.get("id"), "backend": res.get("backend")})
        return {"ok": True, "backend": res.get("backend"), **sc}

    if name == "feed":
        return core.feed(body.get("path", ""), body.get("note", "面板投喂"))

    if name == "keeper":
        want = body.get("action")
        if want == "start":
            COL.start()
            core.ledger_append({"kind": "keeper", "action": "start"})
        elif want == "stop":
            COL.stop()
            core.ledger_append({"kind": "keeper", "action": "stop"})
        elif want != "status":
            return {"ok": False, "error": "action 只能 start/stop/status"}
        return {"ok": True, "running": COL.running(),
                "note": "管家停了之后监控数据不再刷新，培养皿本身照常跑"}

    if name == "corpus_clear":
        d = core.ROOT / "data" / "corpus"
        n = len(list(d.glob("*"))) if d.exists() else 0
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)
        core.ledger_append({"kind": "corpus_clear", "removed": n})
        return {"ok": True, "removed": n}

    if name == "snapshot":
        return core.snapshot(body.get("tag", "手动"))

    if name == "rollback":
        return core.rollback(body.get("name", ""))

    # 下面三个是需要确认的：面板上点了也只是进队列，再点"批准"才执行
    if name == "request_power":
        act = body.get("action")
        if act not in ("start", "stop"):
            return {"ok": False, "error": "action 只能 start/stop"}
        key = core.pending_add("power", {"action": act},
                               "启停培养皿会中断正在进行的观察", who="panel")
        return {"ok": True, "pending_id": key, "note": "已进待确认队列"}

    if name == "request_config":
        key = core.pending_add("config_set",
                               {"key": body.get("key"), "value": body.get("value")},
                               "改配置会改变培养皿行为", who="panel")
        return {"ok": True, "pending_id": key, "note": "已进待确认队列"}

    if name == "request_model":
        key = core.pending_add("load_model", {"path": body.get("path", "")},
                               "换模型等于换掉被观察对象，旧评测分不再可比", who="panel")
        return {"ok": True, "pending_id": key, "note": "已进待确认队列"}

    if name == "approve":
        item = core.pending_pop(body.get("id", ""))
        if not item:
            return {"ok": False, "error": "没有这一项"}
        return core.apply_action(item["action"], item["payload"])

    if name == "reject":
        item = core.pending_pop(body.get("id", ""))
        return {"ok": item is not None}

    return {"ok": False, "error": f"未知动作 {name}"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # 不往控制台刷请求日志
        pass

    def _send(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            html = PAGE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return
        if path == "/api/state":
            self._send(snapshot_state())
            return
        if path == "/api/article":
            # 给外部编辑器页面取稿用。只读发布素材目录下的 .md，
            # 不接受任意路径——这个端点开着 CORS，谁都能调
            q = parse_qs(urlparse(self.path).query)
            name = (q.get("name", ["踩坑文-本地模型部署"])[0] or "").strip()
            src = core.ROOT / "发布素材" / f"{name}.md"
            if not src.exists() or src.parent != (core.ROOT / "发布素材"):
                self._send({"ok": False, "error": "找不到这份稿子",
                            "available": [f.stem for f in
                                          (core.ROOT / "发布素材").glob("*.md")]}, 404)
                return
            text = src.read_text(encoding="utf-8")
            self._send({"ok": True, "name": name, "chars": len(text),
                        "lines": text.count(chr(10)) + 1, "text": text})
            return

        if path == "/api/events":
            q = parse_qs(urlparse(self.path).query)
            self._send(events_since(int(q.get("ledger", ["0"])[0]),
                                    int(q.get("trace", ["0"])[0])))
            return
        if path == "/api/files":
            q = parse_qs(urlparse(self.path).query)
            self._send(list_files(q.get("path", [""])[0]))
            return
        if path == "/api/file":
            q = parse_qs(urlparse(self.path).query)
            self._send(read_file(q.get("path", [""])[0]))
            return
        self._send({"error": "not found"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/upload":
            n = int(self.headers.get("Content-Length") or 0)
            if n > 512 * 1024 * 1024:
                self._send({"ok": False, "error": "单次上传超过 512MB"}, 413)
                return
            try:
                self._send(handle_upload(self.rfile.read(n),
                                         self.headers.get("Content-Type", "")))
            except Exception as e:
                self._send({"ok": False, "error": repr(e)[:300]}, 500)
            return
        if not path.startswith("/api/do/"):
            self._send({"error": "not found"}, 404)
            return
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            body = {}
        try:
            self._send(do_action(path[len("/api/do/"):], body))
        except Exception as e:
            self._send({"ok": False, "error": repr(e)[:400]}, 500)


def main() -> None:
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://127.0.0.1:{PORT}"
    print(f"培养皿控制面板: {url}")
    print("Ctrl+C 停止")
    threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
