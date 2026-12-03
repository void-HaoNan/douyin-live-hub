"""B站 直播间弹幕：用 bilibili-api-python 的 LiveDanmaku。

不自己解包、不自己签名：库负责鉴权、brotli、心跳、重连，我们只挂事件回调。
现在的真实消息名（新版库会发 V2 变体，字段在 data.data.data 的 protobuf 里）：
  DANMU_MSG 弹幕 / SEND_GIFT_V2 礼物 / GUARD_BUY 上舰 /
  SUPER_CHAT_MESSAGE 醒目留言 / INTERACT_WORD_V2 进场与关注。
礼物块字段号不固定（打call 在 6、人气票在 10），按「1=id、2=短字符串」自动找；
价格是金瓜子，统一换算成电池再记账（见 lib/gift_unit.py）。

登录态从 data/bilibili_cookie.json 读（SESSDATA、bili_jct、buvid3、DedeUserID），没有就匿名连。
本模块由独立进程 bili_capture.py 加载，改完要重启采集进程才生效。
"""
import asyncio
import base64
import json
import os
import threading
import time

from bilibili_api import Credential, live

try:
    import affinity as affinity_svc
except Exception:
    affinity_svc = None

try:
    from lib import gift_unit
except Exception:  # 单独跑采集进程时，保证 lib 在路径上
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from lib import gift_unit

from lib.event_envelope import EventDeduplicator, normalize_event
from lib.identity import new_id

HERE = os.path.dirname(os.path.abspath(__file__))


def record_affinity(name: str, kind: str, amount: float = 0.0, user_id: str = "",
                    *, event_id: str = "", session_id: str = "", ts=None) -> dict:
    if affinity_svc is None or not name:
        return {}
    return affinity_svc.record(name, kind, uid=str(user_id or ""), value=amount,
                               source="bilibili", event_id=event_id,
                               session_id=session_id, ts=ts)


def pick_gift_block(top: dict) -> dict:
    """礼物块在不同礼物类型下字段号不一样：打call 在 6，人气票在 10。

    统一规则：找那种「1 号是 id、2 号是短字符串（礼物名）」的嵌套消息。
    """
    for field in (6, 10, 11, 13, 15, 9):
        block = top.get(field)
        if not isinstance(block, bytes):
            continue
        nested = pb_map(block)
        name = pb_text(nested.get(2))
        if name and 1 <= len(name) <= 20 and 1 in nested:
            return nested
    for field in sorted(top):
        block = top.get(field)
        if not isinstance(block, bytes):
            continue
        nested = pb_map(block)
        name = pb_text(nested.get(2))
        if name and 1 <= len(name) <= 20 and 1 in nested:
            return nested
    return {}


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7


def pb_map(blob: bytes) -> dict:
    """把一层 protobuf 解成 {字段号: 值}；嵌套消息原样返回 bytes，用的时候再 pb_map。"""
    out = {}
    pos = 0
    size = len(blob)
    while pos < size:
        try:
            key, pos = _read_varint(blob, pos)
            field, wire = key >> 3, key & 7
            if wire == 0:
                out[field], pos = _read_varint(blob, pos)
            elif wire == 2:
                length, pos = _read_varint(blob, pos)
                out[field] = blob[pos:pos + length]
                pos += length
            elif wire == 5:
                out[field] = blob[pos:pos + 4]
                pos += 4
            elif wire == 1:
                out[field] = blob[pos:pos + 8]
                pos += 8
            else:
                break
        except (IndexError, KeyError):
            break
    return out


def pb_text(value) -> str:
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return ""
    return str(value or "")


def pb_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
EVENTS = os.path.join(HERE, "data", "events.jsonl")
COOKIE_FILE = os.path.join(HERE, "data", "bilibili_cookie.json")
ROOM_API = "https://api.live.bilibili.com/room/v1/Room/get_info"


def login_cookie() -> dict:
    try:
        with open(COOKIE_FILE, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle) or {}
        return {str(k): str(v) for k, v in data.items() if v}
    except Exception:
        return {}


def _credential() -> Credential:
    jar = login_cookie()
    return Credential(sessdata=jar.get("SESSDATA", ""),
                      bili_jct=jar.get("bili_jct", ""),
                      buvid3=jar.get("buvid3", ""),
                      dedeuserid=jar.get("DedeUserID", ""))


def _http_json(url: str) -> dict:
    import urllib.request
    headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://live.bilibili.com/"}
    jar = login_cookie()
    if jar:
        headers["Cookie"] = "; ".join("%s=%s" % (k, v) for k, v in jar.items())
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8", "ignore"))


def room_status(room_id: int) -> dict:
    try:
        data = _http_json("%s?id=%s" % (ROOM_API, room_id))
        info = data.get("data") or {}
        return {"room_id": int(info.get("room_id") or room_id),
                "live_status": int(info.get("live_status") or 0),
                "uid": int(info.get("uid") or 0)}
    except Exception:
        return {"room_id": int(room_id), "live_status": 0, "uid": 0}


_EVENT_DEDUP = EventDeduplicator()
SESSION_ID = new_id("session")


def _native_id_of(data: dict) -> str:
    if not isinstance(data, dict):
        return ""
    for key in ("msg_id", "message_id"):
        value = str(data.get(key) or "").strip()
        if value and value != "0":
            return value
    return ""


def _neutral_affinity(event: dict) -> dict:
    return {"known": False, "viewer_key": event.get("viewer_key") or "",
            "event_id": event.get("event_id") or "", "session_id": event.get("session_id") or "",
            "accepted_enter": False, "duplicate_event": False, "is_first_visit": False,
            "visit_count_known": False, "visits": None, "reentries": None,
            "first_enter": None, "last_enter": None, "days": 0, "chat": 0,
            "gift_battery": 0, "songs": 0, "sings": 0, "score": 0.0,
            "name": event.get("nickname") or ""}


def _append(event: dict, native_id: str = "", fingerprint=None) -> str:
    event["ts"] = time.time()
    event["source"] = "bilibili"
    event = normalize_event(event, native_id, fingerprint)
    try:
        verdict = _EVENT_DEDUP.mark(event)
    except ValueError:
        verdict = "ambiguous"
        event["dedup_status"] = "conflict"
    if verdict == "duplicate":
        return verdict
    if verdict == "new":
        if event["type"] == "enter":
            event["session_id"] = SESSION_ID
        if affinity_svc is not None:
            try:
                event["affinity"] = record_affinity(
                    str(event.get("nickname") or ""), event["type"],
                    amount=float(event.get("total_value") or 0),
                    user_id=str(event.get("user_id") or ""), event_id=str(event.get("event_id") or ""),
                    session_id=str(event.get("session_id") or ""), ts=event.get("ts"))
            except Exception as error:  # noqa: BLE001 - 档案故障不能吞掉原始直播事件
                event["affinity"] = _neutral_affinity(event)
                print(f"[好感度] 落盘失败，B站事件仍保留：{str(error)[:120]}", flush=True)
            if event["affinity"].get("duplicate_event"):
                return "duplicate"
    target = EVENTS if verdict == "new" else os.path.join(
        os.path.dirname(EVENTS), "ambiguous_events.jsonl")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    return verdict


class BiliSource:
    def __init__(self, room_id: int, logger=None):
        self.room_id = int(room_id)
        self.logger = logger or (lambda msg: None)
        self._stop = threading.Event()
        self._thread = None
        self._loop = None
        self._client = None
        self._last_seen = time.time()   # 最后一次收到任何推送的时间，用来看连接是不是假活
        self._seen = {}                 # 这一分钟收到的事件类型计数（排查收不到进场用）
        self._seen_at = time.time()
        self.status = {"connected": False, "room_id": self.room_id,
                       "messages": 0, "last_error": ""}

    def _touch(self, payload=None, **_kwargs) -> None:
        """收到任何推送就更新时间戳；心跳（VIEW）也算，90 秒没有就当连接死了。

        顺手按类型计数，每一分钟打一行「这一分钟收到了什么」——排查「只有弹幕、
        没有进场/礼物」时，一行日志就能看出是没收到还是收到了没处理。
        """
        self._last_seen = time.time()
        name = ""
        if isinstance(payload, dict):
            name = str(payload.get("type") or "")
        if name:
            self._seen[name] = self._seen.get(name, 0) + 1
        now = time.time()
        if now - getattr(self, "_seen_at", 0.0) >= 60.0 and self._seen:
            summary = "，".join("%s×%d" % (k, v) for k, v in sorted(self._seen.items()))
            self.logger("[B站弹幕] 这一分钟收到：%s" % summary)
            self._seen = {}
            self._seen_at = now

    def _handle_danmaku(self, data: dict) -> None:
        info = (data.get("data") or {}).get("info") or []
        try:
            text = str(info[1])
            user = info[2]
            name = str(user[1])
            uid = str(user[0])
        except Exception:
            return
        if not text or not name:
            return
        verdict = _append({"type": "chat", "nickname": name, "user_id": uid, "text": text},
                          _native_id_of(data), data)
        if verdict == "new":
            self.status["messages"] += 1

    def _handle_gift_v2(self, data: dict) -> None:
        """SEND_GIFT_V2：礼物信息在 protobuf 里（1=uid，2=昵称，6=礼物块）。

        注意结构是 data.data.data：最外层 data["data"] 是整条消息（cmd/danmu/data），
        真正的 pb 在消息自带的 data 字段里，少取一层就拿不到。
        """
        message = data.get("data") if isinstance(data, dict) else None
        body = message.get("data") if isinstance(message, dict) else None
        if not isinstance(body, dict):
            body = message if isinstance(message, dict) else {}
        raw = body.get("pb")
        self.logger("[B站弹幕] SEND_GIFT_V2 到了，pb=%s 字节"
                    % (len(raw) if isinstance(raw, (str, bytes)) else "无"))
        if not raw:
            self._log_gift_shape(body)
            return
        try:
            top = pb_map(base64.b64decode(raw))
        except Exception as error:
            self.logger("[B站弹幕] 礼物 pb 解码失败：%r" % (error,))
            self._log_gift_shape(body)
            return
        name = pb_text(top.get(2))
        gift = pick_gift_block(top)
        gift_name = pb_text(gift.get(2)) or "礼物"
        count = max(1, pb_int(gift.get(3), 1))
        unit_gold = pb_int(gift.get(5))
        gold = unit_gold * count
        unit_value = gift_unit.battery_of(gift_name, unit_gold)
        total_value = unit_value * count
        uid = str(pb_int(top.get(1)) or "")
        if not gift and time.time() - getattr(self, "_gift_block_at", 0.0) > 60.0:
            self._gift_block_at = time.time()
            detail = []
            for field, value in sorted(top.items()):
                if isinstance(value, bytes):
                    nested = pb_map(value)
                    texts = [pb_text(v) for v in nested.values()
                             if isinstance(v, bytes) and pb_text(v)][:3]
                    detail.append("#%d{%s}%s" % (field, ",".join(map(str, nested.keys())), texts))
                else:
                    detail.append("#%d=%s" % (field, value))
            self.logger("[B站弹幕] 礼物找不到礼物块，报文结构：%s" % " ".join(detail)[:400])
        if not name:
            self.logger("[B站弹幕] 礼物 pb 里没有昵称，字段=%s" % sorted(top.keys()))
            self._log_gift_shape(body)
            return
        verdict = _append({"type": "gift", "nickname": name, "user_id": uid,
                           "gift": gift_name, "count": count, "price": unit_value,
                           "unit_value": unit_value, "total_value": total_value,
                           "gold": gold, "unit": "battery"},
                          _native_id_of(data) or _native_id_of(body), body)
        if verdict == "new":
            self.status["messages"] += 1
        now = time.time()
        if now - getattr(self, "_last_gift_log", 0.0) > 3.0:
            self._last_gift_log = now
            self.logger("[B站弹幕] 礼物：%s 送了 %s" % (
                name, gift_unit.describe(gift_name, unit_value, count)))

    def _log_gift_shape(self, gift: dict) -> None:
        """礼物字段一个都对不上时，把结构打出来（限流），别让它静默消失。"""
        now = time.time()
        if now - getattr(self, "_gift_shape_at", 0.0) < 60.0:
            return
        self._gift_shape_at = now
        try:
            preview = json.dumps(gift, ensure_ascii=False)[:400]
        except Exception:
            preview = str(gift)[:400]
        self.logger("[B站弹幕] 收到礼物但认不出字段：%s" % preview)

    def _handle_guard(self, data: dict) -> None:
        message = data.get("data") if isinstance(data, dict) else None
        guard = message.get("data") if isinstance(message, dict) else None
        if not isinstance(guard, dict):
            guard = message or {}
        name = str(guard.get("username") or "")
        if not name:
            return
        level = int(guard.get("guard_level") or 3)
        gift_name = {1: "总督", 2: "提督", 3: "舰长"}.get(level, "大航海")
        count = int(guard.get("num") or 1)
        unit_value = (int(round(float(guard.get("price") or 0) * gift_unit.BATTERY_PER_YUAN))
                      or gift_unit.battery_of(gift_name))
        total_value = unit_value * count
        uid = str(guard.get("uid") or "")
        try:
            import privilege
            privilege.set_guard("bilibili", name, level)
        except Exception:
            pass
        verdict = _append({"type": "gift", "nickname": name, "user_id": uid,
                           "gift": gift_name, "count": count, "price": unit_value,
                           "unit_value": unit_value, "total_value": total_value, "unit": "battery"},
                          _native_id_of(data), data)
        if verdict == "new":
            self.status["messages"] += 1

    def _handle_super_chat(self, data: dict) -> None:
        message = data.get("data") if isinstance(data, dict) else None
        chat = message.get("data") if isinstance(message, dict) else None
        if not isinstance(chat, dict):
            chat = message or {}
        user = chat.get("user_info") or {}
        name = str(user.get("uname") or "")
        if not name:
            return
        battery = int(round(float(chat.get("price") or 0) * gift_unit.BATTERY_PER_YUAN))
        uid = str(user.get("uid") or "")
        verdict = _append({"type": "gift", "nickname": name, "user_id": uid,
                           "gift": "醒目留言", "count": 1, "price": battery,
                           "unit_value": battery, "total_value": battery, "unit": "battery",
                           "text": str(chat.get("message") or "")},
                          _native_id_of(data), data)
        if verdict == "new":
            self.status["messages"] += 1

    def _handle_interact(self, data: dict) -> None:
        # 同 SEND_GIFT_V2：真正的字段在 data.data.data 里，外层还包着 cmd/danmu
        message = data.get("data") if isinstance(data, dict) else None
        body = message.get("data") if isinstance(message, dict) else None
        if not isinstance(body, dict):
            body = message if isinstance(message, dict) else {}
        # 库有时会顺手把 pb 解到 pb_decoded；没有就自己解（1=uid，2=昵称，5=动作类型）
        decoded = body.get("pb_decoded") if isinstance(body, dict) else None
        if isinstance(decoded, dict) and decoded.get("uname"):
            body = decoded
        name = str(body.get("uname") or "")
        uid = body.get("uid")
        kind_value = body.get("msg_type")
        if not name:
            raw = body.get("pb") if isinstance(body, dict) else None
            if raw:
                try:
                    top = pb_map(base64.b64decode(raw))
                    name = pb_text(top.get(2))
                    uid = top.get(1)
                    kind_value = top.get(5)
                except Exception:
                    name = ""
        if not name:
            now = time.time()
            if now - getattr(self, "_interact_shape_at", 0.0) > 60.0:
                self._interact_shape_at = now
                try:
                    preview = json.dumps(body, ensure_ascii=False)[:300]
                except Exception:
                    preview = str(body)[:300]
                self.logger("[B站弹幕] 收到进场但认不出昵称：%s" % preview)
            return
        try:
            kind = int(kind_value or 1)
        except (TypeError, ValueError):
            kind = 1
        verdict = _append({"type": {1: "enter", 2: "follow", 3: "share"}.get(kind, "enter"),
                           "nickname": name, "user_id": str(uid or body.get("uid") or "")},
                          _native_id_of(data) or _native_id_of(body), data)
        if verdict == "new":
            self.status["messages"] += 1
        now = time.time()
        if now - getattr(self, "_last_enter_log", 0.0) > 3.0:
            self._last_enter_log = now
            self.logger("[B站弹幕] 进场：%s（msg_type=%s）"
                        % (name, {1: "enter", 2: "follow", 3: "share"}.get(kind, kind)))

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="bili-danmaku")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except Exception as error:
            self.status["last_error"] = str(error)[:80]
            self.logger("[B站弹幕] 线程退出：%s" % str(error)[:60])
        finally:
            self.status["connected"] = False

    async def _main(self) -> None:
        backoff = 3.0
        while not self._stop.is_set():
            try:
                real = int(room_status(self.room_id).get("room_id") or self.room_id)
                credential = _credential()
                logged = bool(getattr(credential, "sessdata", ""))
                self.logger("[B站弹幕] 连接房间 %s（bilibili-api，%s）"
                            % (real, "登录态" if logged else "匿名"))
                client = live.LiveDanmaku(real, credential=credential, max_retry=3)
                client.on("DANMU_MSG")(self._handle_danmaku)
                # 真实礼物推的是 SEND_GIFT_V2，信息在 protobuf 里
                client.on("SEND_GIFT_V2")(self._handle_gift_v2)
                client.on("GUARD_BUY")(self._handle_guard)
                client.on("SUPER_CHAT_MESSAGE")(self._handle_super_chat)
                client.on("INTERACT_WORD")(self._handle_interact)
                # 2026-11-02：B站 现在发的是 INTERACT_WORD_V2（用户信息在 pb 里），
                # 只认旧名字一条真实进场都收不到，两个都挂上。
                client.on("INTERACT_WORD_V2")(self._handle_interact)
                client.on("ALL")(self._touch)
                self._client = client
                self._last_seen = time.time()
                task = asyncio.ensure_future(client.connect())
                counter = self.status["messages"]
                last_report = time.time()
                while not self._stop.is_set() and not task.done():
                    await asyncio.sleep(1.0)
                    if not self.status["connected"]:
                        self.status["connected"] = True
                        self.status["room_id"] = real
                        self.status["last_error"] = ""
                        backoff = 3.0
                        self.logger("[B站弹幕] 已连上房间 %s" % real)
                    if time.time() - last_report >= 30:
                        last_report = time.time()
                        self.logger("[B站弹幕] 30 秒内新增事件 %d 条"
                                    % (self.status["messages"] - counter))
                        counter = self.status["messages"]
                    # 心跳也走 ALL：90 秒一条数据都没有，说明这条 ws 已经假活（库不会自己发现），
                    # 主动掐掉重连，否则弹幕/进场会静默收不到。
                    if time.time() - self._last_seen > 90:
                        self.logger("[B站弹幕] 90 秒没收到任何数据，判定连接已死，重连")
                        self.status["connected"] = False
                        task.cancel()
                        raise RuntimeError("heartbeat timeout")
                if not task.done():
                    task.cancel()
            except Exception as error:
                self.status["connected"] = False
                self.status["last_error"] = str(error)[:80]
                self.logger("[B站弹幕] 断开：%s，%.0f 秒后重连"
                            % (str(error)[:60], backoff))
            finally:
                self._client = None
            if self._stop.is_set():
                break
            await asyncio.sleep(backoff)
            backoff = min(60.0, backoff * 1.5)
