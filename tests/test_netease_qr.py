"""扫码登录的协议层测试：状态机、cookie 归一、登录态校验、歌单列表。

用本地假接口跑，不碰真网易云、不碰 data/。重点锁三条上次失败过的行为：
1. 800 过期必须报 expired，不能当 wait 卡住；
2. 803 但 cookie 为空必须报 error，不能假装成功；
3. 登录态必须带 cookie 去验，验不过就是没登上。
"""
import base64
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import netease_qr

PNG = b"\x89PNG\r\n\x1a\n" + b"fake-image-bytes"
PNG_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()

STATE = {"check": 801, "cookie": "", "logged": False, "playlists": False}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 静音
        pass

    def do_GET(self):  # 标准库要求的名字
        path = self.path.split("?", 1)[0]
        if path == "/login/qr/key":
            body = {"code": 200, "data": {"unikey": "KEY-1"}}
        elif path == "/login/qr/create":
            body = {"code": 200, "data": {"qrurl": "https://music.163.com/login?codekey=KEY-1",
                                          "qrimg": PNG_URL}}
        elif path == "/login/qr/check":
            body = {"code": STATE["check"], "message": "m", "cookie": STATE["cookie"]}
        elif path == "/login/status":
            if STATE["logged"]:
                body = {"data": {"code": 200,
                                 "account": {"id": 42},
                                 "profile": {"userId": 42, "nickname": "斜阳"}}}
            else:
                body = {"data": {"code": 200, "account": None, "profile": None}}
        elif path == "/user/playlist":
            rows = [{"id": 7, "name": "直播歌单", "trackCount": 120}] if STATE["playlists"] else []
            body = {"code": 200, "playlist": rows}
        else:
            body = {"code": 404}
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def main() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 1. 接口在
        assert netease_qr.available(base) is True

        # 2. 开扫码：key + 真 PNG 字节（不是 data URL 原文）
        started = netease_qr.start(base)
        assert started["key"] == "KEY-1", started
        assert started["image"] == PNG, started["image"]
        assert "music.163.com/login" in started["qrurl"]

        # 3. 状态机：801 / 802 / 800 / 803
        assert netease_qr.check("KEY-1", base)["state"] == "wait"
        STATE["check"] = 802
        assert netease_qr.check("KEY-1", base)["state"] == "scanned"
        STATE["check"] = 800
        assert netease_qr.check("KEY-1", base)["state"] == "expired"
        STATE["check"] = 803

        # 4. 803 但没给 cookie —— 必须算失败，不能糊弄成登录成功
        STATE["cookie"] = ""
        bad = netease_qr.check("KEY-1", base)
        assert bad["state"] == "error" and bad["cookie"] == "", bad

        # 5. 803 且给了裸值 —— 归一成 MUSIC_U=
        STATE["cookie"] = "abc123"
        good = netease_qr.check("KEY-1", base)
        assert good["state"] == "ok", good
        assert good["cookie"] == "MUSIC_U=abc123", good

        # 6. 登录态校验：没登上就是没登上
        STATE["logged"] = False
        assert netease_qr.account("MUSIC_U=abc123", base)["ok"] is False
        # 空 cookie 直接拒，不发请求
        assert netease_qr.account("", base)["ok"] is False

        STATE["logged"] = True
        info = netease_qr.account("MUSIC_U=abc123", base)
        assert info["ok"] is True and info["nickname"] == "斜阳" and info["uid"] == "42", info

        # 7. 歌单：登录了才有
        STATE["playlists"] = True
        rows = netease_qr.playlists("MUSIC_U=abc123", base)
        assert rows == [{"id": "7", "name": "直播歌单", "count": 120}], rows

        # 8. 接口不通：available 返回 False，不抛给界面
        assert netease_qr.available("http://127.0.0.1:1", 0.3) is False
    finally:
        server.shutdown()

    print("test_netease_qr OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
