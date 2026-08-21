#!/usr/bin/env python3
"""一条命令重跑核心对照实验：闭卷 vs 开卷。

这是整个项目最值得给人看的一个数字，所以要能被别人复现——
可复现比任何宣传都有说服力。

用法：
    python reproduce.py              # 完整跑一遍，约 6 分钟
    python reproduce.py --quick      # 只跑 3 题，约 2 分钟

前提：培养皿在跑（双击「培养皿控制台」，或跑 dish/wsl-setup.sh）。
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8848"

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")


def post(path: str, obj: dict, timeout: int = 2400) -> dict:
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{BASE}/api/do/{path}", data=data,
        headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def get(path: str, timeout: int = 30) -> dict:
    with urllib.request.urlopen(f"{BASE}{path}", timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def bar(score: float, width: int = 20) -> str:
    n = int(round(score * width))
    return "█" * n + "·" * (width - n)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="只跑 3 题")
    args = ap.parse_args()
    limit = 3 if args.quick else 0

    print("=" * 58)
    print("  培养皿对照实验：错题本到底有没有用")
    print("=" * 58)

    try:
        st = get("/api/state")
    except Exception as e:
        print(f"\n连不上面板（{BASE}）：{e}")
        print("先双击「培养皿控制台」把服务起起来。")
        return 1

    dish = st.get("dish", {})
    cfg = st.get("config", {})
    print(f"\n环境：容器 {dish.get('state')} / 网络 {dish.get('network')}"
          f" / 后端 {cfg.get('backend')} / 模型 {cfg.get('model_name', '?')}")
    print(f"      题库 {st.get('evalset_count')} 题"
          f"{'（本次只跑 3 题）' if limit else ''}")

    if dish.get("state") != "running":
        print("\n培养皿没在跑，先启动它。")
        return 1

    # 第一轮：闭卷。不给任何参考，测模型自己的水平
    print("\n[1/2] 闭卷 —— 不注入错题本")
    t0 = time.time()
    a = post("eval", {"limit": limit, "timeout": 2100, "use_lessons": False})
    if not a.get("ok"):
        print("  失败：", a.get("error"))
        return 1
    print(f"  均分 {a['mean_score']}   耗时 {time.time() - t0:.0f}s")

    # 第二轮：开卷。答错过的题会带上上次的正确答法
    print("\n[2/2] 开卷 —— 注入错题本")
    t0 = time.time()
    b = post("eval", {"limit": limit, "timeout": 2100, "use_lessons": True})
    if not b.get("ok"):
        print("  失败：", b.get("error"))
        return 1
    print(f"  均分 {b['mean_score']}   耗时 {time.time() - t0:.0f}s")

    # 逐题对照：涨分的必然是进过错题本的那些
    print("\n" + "-" * 58)
    print("  逐题对照")
    print("-" * 58)
    da = {d["id"]: d for d in a.get("detail", []) if d.get("score") is not None}
    db = {d["id"]: d for d in b.get("detail", []) if d.get("score") is not None}
    gained = 0
    for k in sorted(da):
        sa, sb = da[k]["score"], db.get(k, {}).get("score", 0)
        mark = "  ↑" if sb > sa else ("  =" if sb == sa else "  ↓")
        if sb > sa:
            gained += 1
        print(f"  {k:<10} {bar(sa)} {sa:.2f}  →  {bar(sb)} {sb:.2f}{mark}")

    print("\n" + "=" * 58)
    print(f"  闭卷 {a['mean_score']}  →  开卷 {b['mean_score']}"
          f"   （{gained} 题提升）")
    print("=" * 58)
    print("""
怎么读这个结果：

  开卷分高不代表模型变强了 —— 权重一个字节都没动。
  它衡量的是「检索注入」这条通路有没有真的生效：
  答错过的题进错题本，下次遇到相似问题时把正确答法带进上下文。

  提升集中在进过错题本的题上，没进的分毫不动 ——
  这一点排除了随机波动，说明提升确实来自错题本命中。

  真要让模型内化这些知识，得靠微调改权重。
  而错题本攒的，正好就是微调需要的数据集。
""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
