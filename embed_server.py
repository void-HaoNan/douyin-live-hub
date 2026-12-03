"""本地嵌入服务：给 AstrBot 提供 OpenAI 兼容的 /v1/embeddings。

模型用 fastembed 的 BAAI/bge-small-zh-v1.5（中文效果好、512 维、CPU 上毫秒级），
不联网、不花钱，解决智谱额度用光后记忆检索失败的问题。
"""

from __future__ import annotations

import os as _os
if _os.name == "nt":
    try:
        import ctypes as _ctypes
        _ctypes.windll.kernel32.SetConsoleTitleW('本地嵌入 8899')
    except Exception:
        pass

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from fastembed import TextEmbedding

MODEL_NAME = "bge-small-zh-v1.5"
PORT = 8899

_model: TextEmbedding | None = None
_lock = threading.Lock()
_load_lock = threading.Lock()


def log(message: str) -> None:
    """窗口里能看到的运行日志：带时间，立刻刷出去。"""
    print(time.strftime("%H:%M:%S"), message, flush=True)


def model() -> TextEmbedding:
    global _model
    if _model is None:
        # 单独一把锁：_lock 在请求路径里已经拿着，再进这里会死锁
        with _load_lock:
            if _model is None:
                _model = TextEmbedding(model_name="BAAI/bge-small-zh-v1.5")
    return _model


class Handler(BaseHTTPRequestHandler):
    def _json(self, payload: dict, code: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/v1/models"):
            self._json({"object": "list", "data": [{"id": MODEL_NAME, "object": "model"}]})
            return
        self._json({"ok": True})

    def do_POST(self):
        if not self.path.startswith("/v1/embeddings"):
            self._json({"error": "not found"}, 404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            payload = {}
        text = payload.get("input")
        if isinstance(text, str):
            texts = [text]
        elif isinstance(text, list):
            texts = [str(t) for t in text]
        else:
            self._json({"error": "input 必须是字符串或数组"}, 400)
            return
        started = time.time()
        with _lock:
            vectors = [list(map(float, v)) for v in model().embed(texts)]
        log(f"嵌入 {len(texts)} 条 / {sum(len(x) for x in texts)} 字 / "
            f"{(time.time() - started) * 1000:.0f} ms")
        self._json({
            "object": "list",
            "model": MODEL_NAME,
            "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vectors)],
            "usage": {"prompt_tokens": 0, "total_tokens": 0},
        })

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    log(f"本地嵌入 {PORT} 启动中：BAAI/{MODEL_NAME}（512 维，CPU，给记忆检索用）")
    # 先监听、再后台加载模型：模型冷加载要一两分钟（首次还要下载），
    # 以前先加载后监听，守护每 20 秒探端口都探不到，就当成死了反复重启，
    # 一晚上能堆出好几个进程互相抢 CPU，越抢越慢。
    threading.Thread(target=model, daemon=True).start()
    log(f"端口已监听 http://127.0.0.1:{PORT}/v1/embeddings（模型后台加载中）")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
