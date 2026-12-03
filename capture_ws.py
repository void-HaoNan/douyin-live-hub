"""抖音弹幕采集（直连 WebSocket，不开浏览器）。

底层用开源仓库 DouyinLiveWebFetcher（saermart），只做一件事：把聊天消息按统一格式
写进 data/events.jsonl，再由中台广播给适配器。

2026-11-03 起它由独立进程 douyin_capture.py 加载（单实例 + pid 文件），中台重启不会把采集
一起带走；中台起来后从断点续读、补播 120 秒内的事件。改这个文件要重启采集进程才生效。
依赖：requests / betterproto / websocket-client / py-mini-racer（已装）。
"""

from __future__ import annotations

import json
import os

try:
    import affinity
except Exception:
    affinity = None
import sys
import time

from lib.event_envelope import EventDeduplicator, normalize_event
from lib.identity import new_id

HERE = os.path.dirname(os.path.abspath(__file__))
GIFT_DEBUG = os.path.join(HERE, "data", "gift_debug.log")


def _log_gift_debug(text: str) -> None:
    """礼物通道排错：收到了什么、解析成什么都有据可查（只在礼物相关时写，不刷屏）。"""
    try:
        os.makedirs(os.path.dirname(GIFT_DEBUG), exist_ok=True)
        with open(GIFT_DEBUG, "a", encoding="utf-8") as handle:
            handle.write("%s %s\n" % (time.strftime("%H:%M:%S"), text))
    except OSError:
        pass


def _find_vendor() -> str:
    """第三方抖音采集库 DouyinLiveWebFetcher 在哪。

    这个目录**不进仓库、也不进安装包**，所以换机器只能靠设置 ``path.douyin_vendor``；
    源码版默认放在项目上一级的 ``_vendor/`` 里。
    """
    candidates = []
    try:
        from lib import settings

        configured = str(settings.get("path.douyin_vendor") or "").strip()
        if configured:
            candidates.append(configured)
    except Exception:  # noqa: BLE001 - 设置读不到就只用默认位置
        pass
    candidates.append(os.path.join(os.path.dirname(HERE), "_vendor", "DouyinLiveWebFetcher"))
    candidates.append(os.path.join(HERE, "_vendor", "DouyinLiveWebFetcher"))
    for path in candidates:
        if os.path.isfile(os.path.join(path, "liveMan.py")):
            return path
    return ""


VENDOR = _find_vendor()
if VENDOR:
    sys.path.insert(0, VENDOR)
    os.chdir(VENDOR)

    from liveMan import DouyinLiveWebFetcher  # noqa: E402
    from protobuf.douyin import ChatMessage  # noqa: E402
else:
    # 没有第三方库也允许 import：中台照样起得来，抖音采集到 main() 时给一句人话
    class DouyinLiveWebFetcher:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            raise RuntimeError("缺少 DouyinLiveWebFetcher")

    ChatMessage = None  # type: ignore[assignment]

CONFIG = os.path.join(HERE, "data", "config.json")
EVENTS = os.path.join(HERE, "data", "events.jsonl")


def _uid_of(user) -> str:
    """观众 uid：优先 id_str（字符串原文），其次数值 id，最后 sec_uid。

    抖音 protobuf 的 User 同时有 id（uint64）和 id_str（字符串）：
    前者是 Python 大整数，后者是服务端原文，取 id_str 更稳。
    """
    for name in ("id_str", "id", "sec_uid"):
        value = str(getattr(user, name, "") or "").strip()
        if value and value != "0":
            return value
    return ""


def _event_native_id(message) -> str:
    value = str(getattr(getattr(message, "common", None), "msg_id", "") or "").strip()
    return value if value and value != "0" else ""


_EVENT_DEDUP = EventDeduplicator()
SESSION_ID = new_id("session")
CONNECTION = {"connected": False, "phase": "stopped", "last_error": "",
              "last_event_at": 0.0, "last_open_at": 0.0, "last_close_at": 0.0,
              "cookie_fields": 0}


def health() -> dict:
    return dict(CONNECTION)


def _append_event_line(path: str, record: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _neutral_affinity(record: dict) -> dict:
    return {"known": False, "viewer_key": record.get("viewer_key") or "",
            "event_id": record.get("event_id") or "", "session_id": record.get("session_id") or "",
            "accepted_enter": False, "duplicate_event": False, "is_first_visit": False,
            "visit_count_known": False, "visits": None, "reentries": None,
            "first_enter": None, "last_enter": None, "days": 0, "chat": 0,
            "gift_battery": 0, "songs": 0, "sings": 0, "score": 0.0,
            "name": record.get("nickname") or ""}


def _write_event(record: dict, native_id: str = "", fingerprint=None) -> str:
    record = normalize_event(record, native_id, fingerprint)
    target = EVENTS
    try:
        verdict = _EVENT_DEDUP.mark(record)
        if verdict == "duplicate":
            return verdict
        if verdict == "ambiguous":
            target = os.path.join(os.path.dirname(EVENTS), "ambiguous_events.jsonl")
    except ValueError:
        verdict = "ambiguous"
        record["dedup_status"] = "conflict"
        target = os.path.join(os.path.dirname(EVENTS), "ambiguous_events.jsonl")
    if verdict == "new":
        if record["type"] == "enter":
            record["session_id"] = SESSION_ID
        if affinity is not None:
            try:
                record["affinity"] = affinity.record(
                    str(record.get("nickname") or ""), record["type"],
                    uid=str(record.get("user_id") or ""),
                    value=float(record.get("total_value") or 0),
                    source="douyin", viewer_key=str(record.get("viewer_key") or ""),
                    event_id=str(record.get("event_id") or ""),
                    session_id=str(record.get("session_id") or ""), ts=record.get("ts"))
            except Exception as error:  # noqa: BLE001 - 档案故障不能吞掉原始直播事件
                record["affinity"] = _neutral_affinity(record)
                print(f"[好感度] 落盘失败，事件仍保留：{str(error)[:120]}", flush=True)
            if record["affinity"].get("duplicate_event"):
                return "duplicate"
    _append_event_line(target, record)
    if verdict == "new":
        CONNECTION["last_event_at"] = time.time()
    return verdict


DEFAULT_ROOM = ""      # 留空：没配房间号就不启动采集，绝不带任何人的房间号
LOCK = os.path.join(HERE, "data", "capture.lock")
PID = os.path.join(HERE, "data", "capture.pid")


def load_config() -> dict:
    try:
        with open(CONFIG, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return {}


def acquire_single_instance() -> bool:
    os.makedirs(os.path.dirname(LOCK), exist_ok=True)
    try:
        import msvcrt
        handle = open(LOCK, "a+")
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        globals()["_HANDLE"] = handle
        with open(PID, "w", encoding="utf-8") as pid_file:
            pid_file.write(str(os.getpid()))
        return True
    except OSError:
        return False


class RelayFetcher(DouyinLiveWebFetcher):
    """只拦聊天消息，其余消息全部静默，省得刷屏。"""

    # 诊断：统计收到的消息类型，排查「只有进场没有聊天」
    _SEE_METHOD: dict = {}
    _SEE_AT = {"at": 0.0}
    #: 连击礼物攒在这里，等 repeat_end=1 结算（key 用 group_id，退化为 昵称|礼物名）
    _GIFT_COMBO: dict = {}

    def _wsOnOpen(self, ws):
        CONNECTION.update({"connected": True, "phase": "connected",
                           "last_open_at": time.time(), "last_error": ""})
        super()._wsOnOpen(ws)

    def _wsOnError(self, ws, error):
        CONNECTION.update({"connected": False, "phase": "reconnecting",
                           "last_error": str(error)[:160]})
        super()._wsOnError(ws, error)

    def _wsOnClose(self, ws, *args):
        global _FETCHER
        CONNECTION.update({"connected": False, "phase": "stopped",
                           "last_close_at": time.time()})
        try:
            super()._wsOnClose(ws, *args)
        finally:
            if _FETCHER is self:
                _FETCHER = None

    def _wsOnMessage(self, ws, message):
        try:
            import gzip

            import websocket
            from protobuf.douyin import PushFrame, Response

            package = PushFrame().parse(message)
            payload = bytes(package.payload or b"")
            if payload.startswith(b"\x1f\x8b"):
                payload = gzip.decompress(payload)
            response = Response().parse(payload)
            if response.need_ack:
                ack = PushFrame(log_id=package.log_id, payload_type="ack",
                                payload=response.internal_ext.encode("utf-8")).SerializeToString()
                ws.send(ack, websocket.ABNF.OPCODE_BINARY)
            handlers = {
                "WebcastChatMessage": self._parseChatMsg,
                "WebcastGiftMessage": self._parseGiftMsg,
                "WebcastLikeMessage": self._parseLikeMsg,
                "WebcastMemberMessage": self._parseMemberMsg,
                "WebcastSocialMessage": self._parseSocialMsg,
                "WebcastRoomUserSeqMessage": self._parseRoomUserSeqMsg,
                "WebcastFansclubMessage": self._parseFansclubMsg,
                "WebcastControlMessage": self._parseControlMsg,
                "WebcastEmojiChatMessage": self._parseEmojiChatMsg,
                "WebcastRoomStatsMessage": self._parseRoomStatsMsg,
                "WebcastRoomMessage": self._parseRoomMsg,
                "WebcastRoomRankMessage": self._parseRankMsg,
                "WebcastRoomStreamAdaptationMessage": self._parseRoomStreamAdaptationMsg,
            }
            for msg in response.messages_list:
                method = str(msg.method or "")
                RelayFetcher._SEE_METHOD[method] = RelayFetcher._SEE_METHOD.get(method, 0) + 1
                if "Gift" in method:
                    raw = bytes(msg.payload or b"")
                    _log_gift_debug("收到 %s（%d 字节）hex=%s" % (method, len(raw), raw[:80].hex()))
                handler = handlers.get(method)
                if handler is not None:
                    try:
                        handler(msg.payload)
                    except Exception as error:
                        print(f"[采集] {method} 处理失败：{str(error)[:100]}", flush=True)
            now = time.time()
            if now - RelayFetcher._SEE_AT["at"] >= 300:
                RelayFetcher._SEE_AT["at"] = now
                print(f"[诊断] 消息类型统计：{RelayFetcher._SEE_METHOD}", flush=True)
                _log_gift_debug("消息类型统计：" + json.dumps(
                    RelayFetcher._SEE_METHOD, ensure_ascii=False))
        except Exception as error:  # noqa: BLE001 - 单帧异常不能打断后续帧
            print(f"[采集] 帧解析失败：{str(error)[:100]}", flush=True)

    # 这些消息只会打印一大堆对象，直播场景用不上，直接吞掉
    def _parseGiftMsg(self, payload):
        """礼物：连击按一串只结算一次，避免刷礼物时感谢刷屏、金额翻倍。

        抖音连击礼物会连续推多条：repeat_count 从 1 涨到 N，最后一条 repeat_end=1
        才代表这串结束。以前每条都写一个事件——实测一个人送「鲜花 ×2」被写成
        x1/x2/x2 三条（2026-11-14 现场），插件那边再被去重键吃掉，只剩一句感谢。
        现在：没结束的先攒着不写，repeat_end=1 时按 repeat_count 结算一次。
        """
        try:
            from protobuf.douyin import GiftMessage
            message = GiftMessage().parse(payload)
            user = getattr(message, "user", None)
            gift = getattr(message, "gift", None)
            nickname = str(getattr(user, "nick_name", "") or "").strip()
            name = str(getattr(gift, "name", "") or "").strip()
            price = int(getattr(gift, "diamond_count", 0) or 0)
            if not nickname or not name:
                return
            uid = _uid_of(user)
            repeat_end = int(getattr(message, "repeat_end", 0) or 0)
            repeat_count = int(getattr(message, "repeat_count", 0) or 0)
            combo_count = int(getattr(message, "combo_count", 0) or 0)
            group = int(getattr(message, "group_id", 0) or 0)
            key = group or f"{uid or nickname}|{name}"
            if not repeat_end and repeat_count:
                # 连击进行中：只记一下，等最后一条结算
                RelayFetcher._GIFT_COMBO[key] = {"nickname": nickname, "gift": name,
                                                 "price": price, "count": repeat_count,
                                                 "at": time.time()}
                return
            pending = RelayFetcher._GIFT_COMBO.pop(key, None) or {}
            count = max(repeat_count, int(pending.get("count") or 0), combo_count, 1)
            record = {"type": "gift", "nickname": nickname, "user_id": uid,
                      "gift": name, "price": price, "unit_value": price,
                      "count": count, "total_value": price * count, "ts": time.time()}
            _write_event(record, _event_native_id(message), payload)
            # 学到的价格表，持续累积
            learned_path = os.path.join(os.path.dirname(EVENTS), "gifts_learned.json")
            learned = {}
            if os.path.isfile(learned_path):
                try:
                    learned = json.load(open(learned_path, encoding="utf-8"))
                except Exception:
                    learned = {}
            if price and learned.get(name) != price:
                learned[name] = price
                json.dump(learned, open(learned_path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
            _log_gift_debug(f"{nickname} 送 {name} x{count}（{price} 抖币）")
            try:
                import privilege
                if "星守护" in name or "守护" in name:
                    privilege.set_star_guard("douyin", nickname)
            except Exception:
                pass
            print(f"[礼物] {nickname} 送 {name} x{count}（{price} 抖币）", flush=True)
        except Exception as error:  # noqa: BLE001 - 解析失败要留痕，不能静默吞掉
            _log_gift_debug(f"礼物解析失败：{str(error)[:120]}")

    def _parseRankMsg(self, payload):
        return

    def _parseLikeMsg(self, payload):
        return

    def _parseMemberMsg(self, payload):
        """每个有效推送都落成事实；场次和重复事件由统一去重与好感度层判断。"""
        try:
            from protobuf.douyin import MemberMessage
            message = MemberMessage().parse(payload)
            user = getattr(message, "user", None)
            nickname = str(getattr(user, "nick_name", "") or "").strip()
            if not nickname:
                return
            _write_event({"type": "enter", "nickname": nickname, "ts": time.time(),
                          "uid": _uid_of(user)}, _event_native_id(message), payload)
            print(f"[进场] {nickname}", flush=True)
        except Exception as error:
            print(f"[进场] 解析或落盘失败：{str(error)[:120]}", flush=True)

    def _parseSocialMsg(self, payload):
        """关注/分享：抖音把「关注了主播」放在 SocialMessage 里，action=1 是关注，2 是分享。"""
        try:
            from protobuf.douyin import SocialMessage
            message = SocialMessage().parse(payload)
            user = getattr(message, "user", None)
            nickname = str(getattr(user, "nick_name", "") or "").strip()
            action = int(getattr(message, "action", 0) or 0)
            if not nickname:
                return
            if action != 1:
                print(f"[社媒] {nickname} action={action}（不是关注，先忽略）", flush=True)
                return
            _write_event({"type": "follow", "nickname": nickname, "ts": time.time(),
                          "uid": _uid_of(user)}, _event_native_id(message), payload)
            print(f"[关注] {nickname}", flush=True)
        except Exception as error:
            print(f"[关注] 解析或落盘失败：{str(error)[:120]}", flush=True)

    def _parseRoomUserSeqMsg(self, payload):
        return

    def _parseFansclubMsg(self, payload):
        return

    def _parseEmojiChatMsg(self, payload):
        return

    def _parseRoomStatsMsg(self, payload):
        return

    def _parseRoomMsg(self, payload):
        return

    def _parseControlMsg(self, payload):
        return

    def _parseChatMsg(self, payload):
        try:
            message = ChatMessage().parse(payload)
        except Exception as error:  # noqa: BLE001 - 解析失败要留证据
            print(f"[诊断] 聊天解析失败：{type(error).__name__} {str(error)[:100]}", flush=True)
            return
        nickname = str(
            getattr(message.user, "nick_name", "")
            or getattr(message.user, "nickname", "")
            or ""
        ).strip()
        content = str(getattr(message, "content", "") or "").strip()
        if not nickname or not content:
            return
        user_id = _uid_of(message.user)
        record = {
            "type": "chat",
            "source": "douyin",
            "nickname": nickname,
            "user_id": user_id,
            "text": content,
            "ts": time.time(),
            "room": str(getattr(message, "room_id", "") or ""),
        }
        _write_event(record, _event_native_id(message), payload)
        print(f"[{time.strftime('%H:%M:%S')}] {nickname}: {content}", flush=True)



COOKIE_FILE = os.path.join(HERE, "data", "douyin_cookie.json")


def _load_cookie() -> str:
    """读登录 cookie，转成 "k=v; k=v"。没有就返回空串（退回未登录）。"""
    try:
        with open(COOKIE_FILE, encoding="utf-8-sig") as handle:
            items = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return ""
    if isinstance(items, dict):
        items = [{"name": key, "value": value} for key, value in items.items()]
    pairs = []
    for item in items or []:
        name = str((item or {}).get("name") or "").strip()
        value = str((item or {}).get("value") or "").strip()
        if name and value:
            pairs.append(f"{name}={value}")
    return "; ".join(pairs)


def _uid_from_cookie(cookie: str) -> str:
    """从登录 cookie 里解出用户 id：web_sign_token 是 JWT，中间那段 base64 里有 id。"""
    import base64

    for pair in cookie.split("; "):
        name, _, value = pair.partition("=")
        if name != "web_sign_token" or not value:
            continue
        try:
            payload = value.split(".")[1]
            payload += "=" * (-len(payload) % 4)
            data = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
            return str(data.get("id") or "").strip()
        except (IndexError, ValueError, KeyError):  # noqa: BLE001 - 解不出来就用默认游客 id
            return ""
    return ""


def _attach_cookie(fetcher) -> None:
    """注入登录字段；ttwid 由采集库在每次连接前重新获取，不能带旧值。"""
    cookie = _load_cookie()
    if not cookie:
        CONNECTION["cookie_fields"] = 0
        print("[采集] 没有登录 cookie，按未登录连接（收不到聊天）", flush=True)
        return
    try:
        pairs = []
        for pair in cookie.split(";"):
            name, _, value = pair.strip().partition("=")
            if name.strip() and value.strip():
                pairs.append((name.strip(), value.strip()))
        CONNECTION["cookie_fields"] = len(pairs)
        connection_cookie = "; ".join(f"{name}={value}" for name, value in pairs
                                      if name.lower() != "ttwid")
        for name, value in pairs:
            if name.lower() != "ttwid":
                fetcher.session.cookies.set(name, value, domain=".douyin.com")
        fetcher.headers["Cookie"] = connection_cookie
        # WebSocket 握手用的是另一套 headers（不在 session 里），必须单独塞进去，
        # 否则礼物消息还是按游客身份推（官方 issue #164：游客不推礼物）
        fetcher.login_cookie = connection_cookie
        # 连接参数里的 user_unique_id 也换成登录用户：cookie 里的 web_sign_token 是个 JWT，
        # 中间那段解出来有用户 id
        user_id = _uid_from_cookie(cookie)
        if user_id:
            fetcher.user_unique_id = user_id
            print(f"[采集] 用登录用户 id 连接：{user_id}", flush=True)
        print(f"[采集] 已带上登录 cookie（{len(pairs)} 个字段，ttwid 连接时刷新）", flush=True)
    except Exception as error:  # noqa: BLE001 - 带不上也照常连
        CONNECTION["last_error"] = "Cookie 注入失败"
        print(f"[采集] cookie 注入失败：{str(error)[:80]}", flush=True)


_FETCHER = None


def main(use_lock: bool = True) -> int:
    """启动抖音采集，句柄留在这里，方便中台随时停掉。"""
    global _FETCHER
    CONNECTION.update({"connected": False, "phase": "starting", "last_error": ""})
    if not VENDOR:
        CONNECTION.update({"phase": "error", "last_error": "缺少 DouyinLiveWebFetcher"})
        print("[capture_ws] 抖音采集缺少 DouyinLiveWebFetcher：把它的目录填到"
              "设置「路径 → 抖音采集库」，或放到项目上一级的 _vendor/ 下", flush=True)
        return 2
    if use_lock and not acquire_single_instance():
        print("[capture_ws] 已经有一个采集在跑，退出", flush=True)
        return 0
    config = load_config()
    room = str(config.get("douyin_room_id") or DEFAULT_ROOM).strip()
    if not room:
        CONNECTION.update({"phase": "stopped", "last_error": "未配置抖音房间号"})
        print("[capture_ws] 没配抖音房间号，采集不启动（去控制台「设置 → 直播与开播」填）", flush=True)
        return 0
    print(f"[capture_ws] 直连采集启动，房间 {room}", flush=True)
    _FETCHER = RelayFetcher(room)
    _attach_cookie(_FETCHER)
    try:
        _FETCHER.start()
    except Exception as error:
        CONNECTION.update({"connected": False, "phase": "error",
                           "last_error": str(error)[:160]})
        _FETCHER = None
        raise
    return 0


def stop() -> None:
    """停掉抖音采集；切平台或双开时要能真停，不是放着空转。"""
    global _FETCHER
    CONNECTION.update({"connected": False, "phase": "stopped"})
    if _FETCHER is None:
        return
    try:
        _FETCHER.stop()
    except Exception:  # noqa: BLE001, S110 - 容错：失败不影响采集
        pass
    _FETCHER = None
    print("[capture_ws] 采集已停止", flush=True)


if __name__ == "__main__":
    sys.exit(main())
