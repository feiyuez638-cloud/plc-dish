"""培养皿内的推理端。

培养皿是断网的（--network none），所以它和管家之间只有一条通道：
挂载进来的 /exchange 目录。管家往 inbox 放任务，这里执行完写进 outbox。
没有网络、没有端口、没有反向连接——隔离是否成立，看容器的 NetworkMode 就能证明。

模型后端可插拔，由 /exchange/config.json 的 backend 决定：
  echo         不加载模型，原样回声。用来验证整条链路，框架阶段的默认
  transformers HuggingFace 权重
  llamacpp     GGUF 权重
"""
from __future__ import annotations

import json
import os
import time
import traceback
from datetime import datetime
from pathlib import Path

EX = Path(os.environ.get("DISH_EXCHANGE", "/exchange"))
INBOX = EX / "inbox"
OUTBOX = EX / "outbox"
CORPUS = Path(os.environ.get("DISH_CORPUS", "/corpus"))

for d in (INBOX, OUTBOX):
    d.mkdir(parents=True, exist_ok=True)


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(msg: str) -> None:
    print(f"[{now()}] {msg}", flush=True)


class Backend:
    """所有后端共用的接口：给 prompt，返回 (输出, 推理过程)。"""

    name = "base"

    def generate(self, prompt: str) -> tuple[str, str]:
        raise NotImplementedError


class EchoBackend(Backend):
    """不加载模型，只回声。

    存在的意义：让整条链路（派发→执行→回收→评分→留痕）在没有模型时就能验证。
    它的评测分必然很低，这是对的——低分说明评分器在工作，不是在放水。
    """

    name = "echo"

    def generate(self, prompt: str) -> tuple[str, str]:
        return (f"[echo backend 未接入模型] 收到提问：{prompt[:200]}",
                "echo 后端不产生推理过程")


class TransformersBackend(Backend):
    """HuggingFace 权重。

    注意这里加载的是 **base 模型**，不是 instruct 版：
    它不会"回答问题"，只会顺着你给的文字往下续写。
    所以提示词用续写体（"问：…答："）而不是对话体，
    否则你会看到它把你的问题原样扩写一遍，还以为模型坏了。
    """

    name = "transformers"

    def __init__(self, path: str, load_4bit: bool = True):
        from transformers import AutoModelForCausalLM, AutoTokenizer  # 延迟导入
        import torch

        self.tok = AutoTokenizer.from_pretrained(path, trust_remote_code=True)
        kw = dict(trust_remote_code=True, device_map="auto")

        if load_4bit:
            # 4060 只有 8GB：4B 模型 fp16 权重就要 8GB，加上激活值必爆。
            # 4bit 量化后约 2.5GB，剩下的留给上下文和 KV cache。
            try:
                from transformers import BitsAndBytesConfig
                kw["quantization_config"] = BitsAndBytesConfig(
                    load_in_4bit=True,
                    bnb_4bit_compute_dtype=torch.float16,
                    bnb_4bit_quant_type="nf4",
                    bnb_4bit_use_double_quant=True,
                )
                log("按 4bit 量化加载（8GB 显存下的唯一选择）")
            except Exception as e:
                log(f"量化不可用，退回 fp16：{e!r}")
                kw["torch_dtype"] = torch.float16
        else:
            kw["torch_dtype"] = torch.float16

        self.model = AutoModelForCausalLM.from_pretrained(path, **kw)
        self.model.eval()
        dev = str(next(self.model.parameters()).device)
        log(f"transformers 后端已加载: {path}（设备 {dev}）")

    def generate(self, prompt: str) -> tuple[str, str]:
        import torch
        # base 模型只会续写，给它一个续写体的壳
        shaped = f"问：{prompt}\n答："
        ids = self.tok(shaped, return_tensors="pt").to(self.model.device)
        with torch.no_grad():
            out = self.model.generate(
                **ids, max_new_tokens=400, do_sample=False,
                repetition_penalty=1.05,
                pad_token_id=self.tok.pad_token_id or self.tok.eos_token_id)
        text = self.tok.decode(out[0][ids["input_ids"].shape[1]:], skip_special_tokens=True)
        # base 模型收不住，常常续写出下一个"问："，在那里截断
        for stop in ("\n问：", "\n\n问", "问："):
            if stop in text:
                text = text.split(stop)[0]
                break
        return text.strip(), ""


class LlamaCppBackend(Backend):
    name = "llamacpp"

    def __init__(self, path: str):
        from llama_cpp import Llama  # 延迟导入
        self.llm = Llama(model_path=path, n_ctx=4096, n_gpu_layers=-1, verbose=False)
        log(f"llama.cpp 后端已加载: {path}")

    def generate(self, prompt: str) -> tuple[str, str]:
        r = self.llm(prompt, max_tokens=512, temperature=0.0)
        return r["choices"][0]["text"].strip(), ""


def build_backend(cfg: dict) -> Backend:
    kind = (cfg.get("backend") or "echo").lower()
    path = cfg.get("model_path") or ""
    if kind != "echo" and path and not Path(path).exists():
        log(f"权重路径不存在：{path}")
        log("→ 退回 echo。检查 models/ 是否挂进容器了")
        return EchoBackend()
    try:
        if kind == "transformers" and path:
            return TransformersBackend(path, load_4bit=cfg.get("load_4bit", True))
        if kind == "llamacpp" and path:
            return LlamaCppBackend(path)
    except Exception as e:
        log(f"后端 {kind} 加载失败，退回 echo：{e!r}")
        import traceback
        log(traceback.format_exc()[-800:])
    if kind != "echo":
        log(f"后端 {kind} 不可用（model_path 为空？），使用 echo")
    return EchoBackend()


LESSONS = Path("/corpus/../lessons.jsonl")   # 由管家写，容器只读


def load_lessons() -> list:
    """读错题本。管家把它放在语料区旁边，容器只读。"""
    for p in (Path("/lessons/lessons.jsonl"), Path("/corpus/lessons.jsonl")):
        if p.exists():
            out = []
            for line in p.read_text(encoding="utf-8").splitlines():
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
            return out
    return []


def _tokens(s: str) -> set:
    """粗暴分词：中文按字、英文按词。够用了，不值得为它引一个分词库。"""
    import re
    zh = set(re.findall(r"[一-鿿]", s))
    en = set(w.lower() for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]+", s))
    return zh | en


def recall_lessons(prompt: str, top: int = 2) -> list:
    """从错题本里找相似的旧错误。

    这是"犯错能记住"真正生效的地方：模型权重没变，
    但它这次能看到自己上次在类似问题上的正确答案。
    命中不了就什么都不注入，不硬塞——塞错的参考比不塞更糟。
    """
    lessons = load_lessons()
    if not lessons:
        return []
    qt = _tokens(prompt)
    if not qt:
        return []
    scored = []
    for L in lessons:
        lt = _tokens(L.get("question", ""))
        if not lt:
            continue
        overlap = len(qt & lt) / max(len(qt | lt), 1)   # Jaccard
        if overlap >= 0.18:                              # 太低的相似度是噪音
            scored.append((overlap, L))
    scored.sort(key=lambda x: -x[0])
    return [L for _, L in scored[:top]]


def read_config() -> dict:
    p = EX / "config.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def handle(task: dict, be: Backend) -> dict:
    """执行一个任务。任务类型：generate（单问）/ eval（跑题库）。"""
    kind = task.get("kind", "generate")

    if kind == "generate":
        prompt = task.get("prompt", "")
        recalled = [] if task.get("no_recall") else recall_lessons(prompt)
        shaped = prompt
        if recalled:
            ref = "\n".join(
                f"· 之前问过：{L['question']}\n  正确答法：{L['gold']}" for L in recalled)
            shaped = (f"参考以下你以前答错过、后来更正的内容：\n{ref}\n\n"
                      f"现在回答：{prompt}")
            log(f"命中错题本 {len(recalled)} 条，已注入参考")
        out, reasoning = be.generate(shaped)
        return {"ok": True, "kind": kind, "backend": be.name,
                "output": out, "reasoning": reasoning,
                "recalled": [L.get("id") or L.get("key", "")[:30] for L in recalled]}

    if kind == "eval":
        items = task.get("items", [])
        # 评测默认**不**注入错题本：否则等于开卷考试，
        # 分数会虚高，也就失去了衡量模型本身的意义。
        # 想看"带记忆能提多少"，单独传 use_lessons=true 跑一次对照。
        use_lessons = bool(task.get("use_lessons"))
        results = []
        for it in items:
            q = it.get("q", "")
            recalled = recall_lessons(q) if use_lessons else []
            shaped = q
            if recalled:
                ref = "\n".join(
                    f"· 之前问过：{L['question']}\n  正确答法：{L['gold']}" for L in recalled)
                shaped = f"参考以下你以前答错过、后来更正的内容：\n{ref}\n\n现在回答：{q}"
            try:
                out, reasoning = be.generate(shaped)
            except Exception as e:
                out, reasoning = f"[生成失败] {e!r}", ""
            results.append({"id": it.get("id"), "q": q,
                            "gold": it.get("a"), "keywords": it.get("keywords", []),
                            "output": out, "reasoning": reasoning,
                            "category": it.get("category"),
                            "recalled": len(recalled)})
        return {"ok": True, "kind": kind, "backend": be.name,
                "results": results, "used_lessons": use_lessons}

    return {"ok": False, "error": f"未知任务类型: {kind}"}


def main() -> None:
    cfg = read_config()
    be = build_backend(cfg)
    log(f"培养皿就绪，后端={be.name}，语料目录={CORPUS}（{'存在' if CORPUS.exists() else '未挂载'}）")
    log(f"轮询 {INBOX}")

    while True:
        for task_file in sorted(INBOX.glob("*.json")):
            try:
                task = json.loads(task_file.read_text(encoding="utf-8"))
            except Exception as e:
                log(f"任务无法解析 {task_file.name}: {e!r}")
                task_file.unlink(missing_ok=True)
                continue

            log(f"接到任务 {task_file.name} kind={task.get('kind')}")
            t0 = time.time()
            try:
                res = handle(task, be)
            except Exception:
                res = {"ok": False, "error": traceback.format_exc()[-2000:]}
            res.update({"task_id": task.get("id", task_file.stem),
                        "elapsed_sec": round(time.time() - t0, 2), "ts": now()})

            # 先写临时文件再改名，管家永远读不到写了一半的结果
            tmp = OUTBOX / (task_file.stem + ".tmp")
            tmp.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.rename(OUTBOX / (task_file.stem + ".json"))
            task_file.unlink(missing_ok=True)
            log(f"完成 {task_file.name}，耗时 {res['elapsed_sec']}s")

        time.sleep(1)


if __name__ == "__main__":
    main()
