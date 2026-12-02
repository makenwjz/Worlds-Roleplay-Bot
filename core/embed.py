# -*- coding: utf-8 -*-
"""本地中文 embedding —— BGE-small-zh-v1.5（ONNX 量化版）。

为什么用本地模型而不是 API：
  实测两个 LLM 通道都不支持 /embeddings（主通道 405、备通道 404），
  而服务器已经装了 onnxruntime，用本地 ONNX 是唯一可行路径。

为什么选量化版：
  服务器 3.6GB 内存、无 swap、可用仅约 1GB。
  量化版 23MB，加载后常驻约 120MB，能扛；fp32 版 95MB 会吃掉太多。

模型文件：/opt/embed_model/model_quantized.onnx
"""
from __future__ import annotations

import os
import threading

import numpy as np

MODEL_DIR = "/opt/embed_model"
ONNX_PATH = os.path.join(MODEL_DIR, "model_quantized.onnx")
TOKENIZER_PATH = os.path.join(MODEL_DIR, "tokenizer.json")

DIM = 512          # bge-small-zh-v1.5 的隐藏层维度
MAX_LEN = 512      # 训练时的最大长度

_lock = threading.Lock()
_sess = None
_tok = None


def available() -> bool:
    return os.path.exists(ONNX_PATH) and os.path.exists(TOKENIZER_PATH)


def _init():
    global _sess, _tok
    if _sess is not None:
        return
    with _lock:
        if _sess is not None:
            return
        import onnxruntime as ort
        from tokenizers import Tokenizer
        # 内存约束（实测踩过）：
        #   batch=32 + 默认线程 → 进程 RSS 1.32GB，被 OOM Killer 杀掉。
        #   这台机器可用内存仅 ~1.1GB 且无 swap，所以：
        #   · 限制 ORT 线程数，减少并行激活值
        #   · 关掉 arena，让内存及时归还（慢一点但不会被杀）
        so = ort.SessionOptions()
        so.intra_op_num_threads = 2
        so.inter_op_num_threads = 1
        so.enable_cpu_mem_arena = False
        so.enable_mem_pattern = False
        _sess = ort.InferenceSession(ONNX_PATH, sess_options=so,
                                     providers=["CPUExecutionProvider"])
        _tok = Tokenizer.from_file(TOKENIZER_PATH)
        _tok.enable_truncation(max_length=MAX_LEN)
        _tok.enable_padding(length=None)


def _mean_pool(last_hidden: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """BGE 用 CLS pooling，不是 mean pooling —— 这点错了效果会明显变差。"""
    return last_hidden[:, 0, :]


def embed_batch(texts: list[str], batch_size: int = 4) -> np.ndarray:
    """返回 (n, 512) 的 float32 数组，已 L2 归一化。"""
    if not texts:
        return np.zeros((0, DIM), dtype=np.float32)
    _init()
    out = []
    for i in range(0, len(texts), batch_size):
        chunk = [t or "" for t in texts[i:i + batch_size]]
        encs = _tok.encode_batch(chunk)
        maxlen = max(len(e.ids) for e in encs) or 1
        ids = np.zeros((len(chunk), maxlen), dtype=np.int64)
        am = np.zeros((len(chunk), maxlen), dtype=np.int64)
        tt = np.zeros((len(chunk), maxlen), dtype=np.int64)
        for j, e in enumerate(encs):
            n = len(e.ids)
            ids[j, :n] = e.ids
            am[j, :n] = e.attention_mask
            tt[j, :n] = e.type_ids
        hidden = _sess.run(None, {
            "input_ids": ids,
            "attention_mask": am,
            "token_type_ids": tt,
        })[0]
        vec = _mean_pool(hidden, am)
        # L2 归一化，之后内积即余弦
        norm = np.linalg.norm(vec, axis=1, keepdims=True)
        norm[norm == 0] = 1.0
        out.append((vec / norm).astype(np.float32))
    return np.vstack(out)


def embed(text: str) -> np.ndarray:
    return embed_batch([text])[0]