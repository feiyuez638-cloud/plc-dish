"""外部模型接入层。

这里的模型跟培养皿里的模型是**两个角色**，别混：

  培养皿里的      被观察对象。必须断网、必须本地权重，
                  否则投喂账本和"增量真空"全部失效。
  这里配的        工具。用来造训练数据、当评审、做对照，
                  跑在管家侧（Windows），可以联网。

DeepSeek 属于后者。真把它接进培养皿，那就不是培养皿了——
是一个联网的 API 客户端，隔离、账本、真空一样都不剩。

密钥存 secrets.json，不进 config.json、不进快照、不进账本。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECRETS = ROOT / "secrets.json"


def load_secrets() -> dict:
    if SECRETS.exists():
        try:
            return json.loads(SECRETS.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_secret(provider: str, key: str) -> dict:
    """写密钥。文件权限收到只有当前用户可读。"""
    s = load_secrets()
    s[provider] = key
    tmp = SECRETS.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, SECRETS)
    try:
        os.chmod(SECRETS, 0o600)
    except Exception:
        pass
    return {"ok": True, "provider": provider, "stored": True}


def get_key(provider: str) -> str:
    """密钥优先取环境变量，其次取 secrets.json。"""
    env = {"deepseek": "DEEPSEEK_API_KEY", "openai": "OPENAI_API_KEY",
           "moonshot": "MOONSHOT_API_KEY", "qwen": "DASHSCOPE_API_KEY"}
    v = os.environ.get(env.get(provider, ""), "")
    return v or load_secrets().get(provider, "")


def mask(key: str) -> str:
    """回显用。永远不要把完整密钥打进日志、账本或界面。"""
    if not key:
        return "（未配置）"
    return f"{key[:6]}…{key[-4:]}（共 {len(key)} 位）"


# --------------------------------------------------------------------------
# provider 定义。全部走 OpenAI 兼容的 /chat/completions，
# 加一个新家只要往这里添一行，不用改调用方
# --------------------------------------------------------------------------
PROVIDERS = {
    "deepseek": {
        "base": "https://api.deepseek.com/v1",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "default": "deepseek-chat",
        "note": "国内直连可用，按 token 计费",
    },
    "moonshot": {
        "base": "https://api.moonshot.cn/v1",
        "models": ["moonshot-v1-8k", "moonshot-v1-32k"],
        "default": "moonshot-v1-8k",
        "note": "备选，未配密钥",
    },
    "qwen": {
        "base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "models": ["qwen-plus", "qwen-max"],
        "default": "qwen-plus",
        "note": "备选，未配密钥",
    },
}


def complete(prompt: str, provider: str = "deepseek", model: str = "",
             system: str = "", timeout: int = 120, max_tokens: int = 1024) -> dict:
    """调一次外部模型。返回 {ok, text, usage, ...}，不抛异常。"""
    cfg = PROVIDERS.get(provider)
    if not cfg:
        return {"ok": False, "error": f"不认识的 provider: {provider}",
                "available": list(PROVIDERS)}
    key = get_key(provider)
    if not key:
        return {"ok": False, "error": f"{provider} 没有配密钥"}

    msgs = ([{"role": "system", "content": system}] if system else []) + \
           [{"role": "user", "content": prompt}]
    payload = json.dumps({
        "model": model or cfg["default"],
        "messages": msgs,
        "max_tokens": max_tokens,
        "stream": False,
    }, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(
        cfg["base"] + "/chat/completions", data=payload,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + key})

    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:400]
        return {"ok": False, "error": f"HTTP {e.code}", "detail": body,
                "elapsed": round(time.time() - t0, 2)}
    except Exception as e:
        return {"ok": False, "error": repr(e)[:300],
                "elapsed": round(time.time() - t0, 2)}

    try:
        text = data["choices"][0]["message"]["content"]
    except Exception:
        return {"ok": False, "error": "返回结构不认识",
                "raw": json.dumps(data, ensure_ascii=False)[:400]}

    return {"ok": True, "provider": provider, "model": model or cfg["default"],
            "text": text, "usage": data.get("usage", {}),
            "elapsed": round(time.time() - t0, 2)}


def ping(provider: str = "deepseek") -> dict:
    """最小连通性测试。故意只要 1 个 token，别为了测试烧钱。"""
    r = complete("hi", provider=provider, max_tokens=1, timeout=30)
    if r.get("ok"):
        return {"ok": True, "provider": provider, "model": r["model"],
                "elapsed": r["elapsed"], "usage": r.get("usage", {}),
                "key": mask(get_key(provider))}
    return {"ok": False, "provider": provider, "error": r.get("error"),
            "detail": r.get("detail", "")[:200], "key": mask(get_key(provider))}


def status() -> dict:
    """各 provider 的配置情况。只回显掩码，不回显完整密钥。"""
    return {p: {"configured": bool(get_key(p)), "key": mask(get_key(p)),
                "models": c["models"], "default": c["default"], "note": c["note"]}
            for p, c in PROVIDERS.items()}
