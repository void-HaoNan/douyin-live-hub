from __future__ import annotations

import os
import sys
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import capture_ws


class FakeFetcher:
    def __init__(self):
        import requests
        self.session = requests.Session()
        self.headers = {}
        self.login_cookie = ""
        self.user_unique_id = ""


def main() -> int:
    failures = []
    fetcher = FakeFetcher()
    raw = "ttwid=old-ttwid; sessionid=dummy-session; sid_guard=dummy-guard"
    with mock.patch.object(capture_ws, "_load_cookie", return_value=raw):
        capture_ws._attach_cookie(fetcher)
    for label, value in (("login_cookie", fetcher.login_cookie), ("headers", fetcher.headers.get("Cookie"))):
        if "ttwid=old-ttwid" in value:
            failures.append(f"{label} 不应再把旧 ttwid 发给采集库")
        if "sessionid=dummy-session" not in value or "sid_guard=dummy-guard" not in value:
            failures.append(f"{label} 丢掉了其他登录字段：{value}")
    if fetcher.session.cookies.get("ttwid") is not None:
        failures.append("session 不应让旧 ttwid 覆盖后续刷新")
    ws_cookie = "ttwid=fresh-ttwid; " + fetcher.login_cookie
    if ws_cookie.count("ttwid=") != 1 or "fresh-ttwid" not in ws_cookie:
        failures.append(f"WebSocket 应只带一个新 ttwid：{ws_cookie}")

    class StartFails(FakeFetcher):
        def start(self):
            raise RuntimeError("模拟连接失败")

    old_fetcher = capture_ws._FETCHER
    try:
        with mock.patch.object(capture_ws, "VENDOR", "vendor"), \
                mock.patch.object(capture_ws, "load_config", return_value={"douyin_room_id": "room"}), \
                mock.patch.object(capture_ws, "RelayFetcher", return_value=StartFails()), \
                mock.patch.object(capture_ws, "_load_cookie", return_value=raw):
            try:
                capture_ws.main(use_lock=False)
            except RuntimeError:
                pass
            else:
                failures.append("启动异常应交给外层重连")
        if capture_ws._FETCHER is not None:
            failures.append("启动失败后不能留下阻止重连的采集对象")
        if capture_ws.health().get("connected"):
            failures.append("启动失败不能显示已连接")
    finally:
        capture_ws._FETCHER = old_fetcher

    import gzip

    from protobuf.douyin import PushFrame, Response

    class FakeSocket:
        def __init__(self):
            self.sent = []

        def send(self, data, opcode):
            self.sent.append((data, opcode))

    for compressed in (False, True):
        payload = Response(need_ack=True, internal_ext="ack-test").SerializeToString()
        if compressed:
            payload = gzip.compress(payload)
        frame = PushFrame(payload=payload, payload_type="normal").SerializeToString()
        socket = FakeSocket()
        try:
            object.__new__(capture_ws.RelayFetcher)._wsOnMessage(socket, frame)
        except Exception as error:  # noqa: BLE001
            failures.append(f"{'gzip' if compressed else '未压缩'}帧解析失败：{error}")
        if not socket.sent:
            failures.append(f"{'gzip' if compressed else '未压缩'}帧没有发送 ACK")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("Cookie 与连接生命周期测试通过：ttwid 唯一、字段保留、失败可重连")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
