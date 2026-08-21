"""培养皿管家 MCP server。

权限边界（用户 2026-08-18 定）：
  自动可做 —— 看、记、快照、回滚、重试
  必须确认 —— 改配置、换模型、启停培养皿
需要确认的工具不直接生效，写进 pending 队列，由 dish_approve 放行。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from mcp.server import MCPServer

import core

mcp = MCPServer("plc-dish-keeper")

CFG = core.load_config()
COL = core.Collector(CFG)
COL.start()

def _pend(action: str, payload: dict, why: str) -> str:
    # 队列落盘：网页面板和管家是两个进程，共享同一个文件才能互相看见
    key = core.pending_add(action, payload, why, who="keeper")
    return json.dumps({
        "status": "需要你确认",
        "id": key,
        "action": action,
        "payload": payload,
        "why": why,
        "how": f"确认后调用 dish_approve('{key}')，放弃调用 dish_reject('{key}')",
    }, ensure_ascii=False, indent=2)


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- 只读：看
@mcp.tool()
def dish_status() -> str:
    """培养皿当前状态：GPU 占用、WSL 发行版是否在跑、容器是否存活、网络是否真的隔离。

    数据来自后台采集线程的最新快照，不是现场执行——所以调用很快，
    且模型不调用时采集也一直在跑。
    """
    snap = COL.latest(8)
    snap["config"] = {k: CFG.get(k) for k in
                      ("domain", "distro", "container", "model_path", "generator")}
    return _j(snap)


@mcp.tool()
def dish_logs(n: int = 50) -> str:
    """采集线程的滚动记录，看状态随时间怎么变（默认最近 50 条）。"""
    return _j(COL.history(n))


@mcp.tool()
def dish_trace(n: int = 10) -> str:
    """培养皿里模型的输入、输出和推理过程留痕（默认最近 10 条）。

    这是"它为什么这么答"的原始证据，评测分数只是它的汇总。
    """
    return _j(core.trace_read(n))


@mcp.tool()
def dish_data_access(n: int = 50) -> str:
    """投喂账本：培养皿里的模型见过哪些数据、什么时候进去的、哈希多少。

    底座模型出厂时已在公开语料上预训练过，"只见过你的数据"做不到；
    能做到并且可验证的是增量真空——进培养皿之后的每一份数据都在这里。
    """
    rows = core.ledger_read(n, kind="feed")
    return _j({"count": len(rows), "entries": rows,
               "说明": "只记录进入培养皿之后的投喂，不覆盖底座模型的预训练语料"})


@mcp.tool()
def dish_ledger(n: int = 50) -> str:
    """完整账本：投喂、快照、回滚、配置变更全部动作的时间线。"""
    return _j(core.ledger_read(n))


@mcp.tool()
def dish_snapshot_list() -> str:
    """列出所有快照。"""
    return _j(core.snapshot_list())


# ------------------------------------------------- 自动可做：记、快照、回滚
@mcp.tool()
def dish_feed(path: str, note: str = "") -> str:
    """把一份数据登记进账本并复制到投喂区（可以是单个文件或整个目录）。

    不走这个工具的数据不该进培养皿——否则账本就不完整，增量真空也就无从证明。
    """
    return _j(core.feed(path, note))


@mcp.tool()
def dish_snapshot(tag: str = "") -> str:
    """给当前数据、题库和配置打一个快照。用硬链接，秒级完成。"""
    return _j(core.snapshot(tag))


@mcp.tool()
def dish_rollback(name: str) -> str:
    """回滚到指定快照。回滚前会自动再打一个 pre-rollback 快照，所以回滚本身也可逆。"""
    return _j(core.rollback(name))


@mcp.tool()
def dish_record_trace(prompt: str, output: str, reasoning: str = "") -> str:
    """手工补一条推理留痕。培养皿自动上报之外的补充记录用。"""
    return _j(core.trace_append(prompt, output, reasoning))


@mcp.tool()
def dish_ask(prompt: str, timeout: int = 120) -> str:
    """向培养皿里的模型提一个问题，结果自动留痕。

    走挂载目录派发——培养皿断网，这是唯一通道。
    """
    res = core.dispatch({"kind": "generate", "prompt": prompt}, timeout)
    if res.get("ok"):
        core.trace_append(prompt, res.get("output", ""), res.get("reasoning", ""),
                          {"backend": res.get("backend"), "elapsed": res.get("elapsed_sec")})
    return _j(res)


@mcp.tool()
def dish_eval(limit: int = 0, timeout: int = 600) -> str:
    """跑题库评测：把题目派进培养皿，收回答案，按关键词覆盖率打分。

    没有客观题库时，"学习曲线"只是记分板——这是判断模型有没有真的变强的唯一依据。
    未标 keywords 的题不计分，只报数量：宁可说这题没法自动评，也不凑一个好看的分。
    """
    items = core.evalset_load()
    if not items:
        return _j({"ok": False, "error": "题库为空", "路径": CFG.get("evalset"),
                   "下一步": "往 evalset/plc.jsonl 里加真实报错与正确改法"})
    if limit:
        items = items[:limit]

    snap = COL.latest(8)
    state = snap.get("dish", {}).get("state")
    if state != "running":
        mode = core.load_config().get("isolation", "process")
        how = ("调 dish_power('start') 起培养皿进程" if mode == "process"
               else "WSL 就绪后跑 dish/bootstrap.sh 建容器")
        return _j({"ok": False, "题目数": len(items),
                   "分类": sorted({i.get("category", "未分类") for i in items}),
                   "error": "培养皿未运行，无法评分", "当前状态": snap.get("dish"),
                   "怎么办": how})

    res = core.dispatch({"kind": "eval", "items": items}, timeout)
    if not res.get("ok"):
        return _j(res)

    sc = core.score(res.get("results", []))
    core.ledger_append({"kind": "eval", "backend": res.get("backend"),
                        "mean_score": sc["mean_score"], "scored": sc["scored_items"],
                        "unscorable": sc["unscorable_items"],
                        "elapsed": res.get("elapsed_sec")})
    for r in res.get("results", []):
        core.trace_append(r.get("q", ""), r.get("output", ""), r.get("reasoning", ""),
                          {"eval_id": r.get("id"), "backend": res.get("backend")})
    return _j({"ok": True, "backend": res.get("backend"), **sc,
               "说明": "关键词覆盖率只是可复现的粗筛，不等于答对"})


# ------------------------------------------------------ 需要确认：改、启停
@mcp.tool()
def dish_config_set(key: str, value: str) -> str:
    """修改管家配置。不直接生效——写进待确认队列，等你放行。"""
    return _pend("config_set", {"key": key, "value": value},
                 "改配置会改变培养皿行为，按你定的权限边界需要你点头")


@mcp.tool()
def dish_load_model(path: str) -> str:
    """换培养皿里的底座模型。不直接生效——写进待确认队列。

    模型路径只进配置，架构不绑定任何具体模型。
    """
    return _pend("load_model", {"path": path},
                 "换模型等于换掉被观察对象，之前的评测分不再可比")


@mcp.tool()
def dish_power(action: str) -> str:
    """启动或停止培养皿容器（action: start / stop）。不直接生效——写进待确认队列。"""
    if action not in ("start", "stop"):
        return _j({"ok": False, "error": "action 只能是 start 或 stop"})
    return _pend("power", {"action": action}, "启停培养皿会中断正在进行的观察")


@mcp.tool()
def dish_pending() -> str:
    """列出所有等你确认的动作（与网页面板共享同一个队列）。"""
    return _j(core.pending_all())


@mcp.tool()
def dish_approve(pending_id: str) -> str:
    """放行一个待确认动作，真正执行它。你在网页面板上批准的效果完全一样。"""
    item = core.pending_pop(pending_id)
    if not item:
        return _j({"ok": False, "error": f"没有这个待确认项: {pending_id}",
                   "现有": list(core.pending_all())})
    res = core.apply_action(item["action"], item["payload"])
    if item["action"] == "config_set":
        CFG.update(core.load_config())
        COL.cfg = CFG
    return _j(res)


@mcp.tool()
def dish_reject(pending_id: str) -> str:
    """放弃一个待确认动作。"""
    item = core.pending_pop(pending_id)
    return _j({"ok": item is not None, "rejected": pending_id})


if __name__ == "__main__":
    mcp.run()
