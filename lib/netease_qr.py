"""网易云扫码登录：手机扫一下自动拿到 cookie，用户不用去浏览器复制任何字符串。

**为什么重做**：2026-11-06 删过一次扫码，`CookieDialog` 里的原话是
「二维码经常出问题，之前就没成功过」。这次重做把当时最可能的三个坑逐条堵上：

1. **状态必须明确**：801 等扫码 / 802 待确认 / 803 成功 / 800 过期。
   过期就明说「二维码过期了，换一张」，不静默卡住——「出问题」最可能就是这个。
2. **先验再存**：拿到 cookie 之后必须用 `/login/status?cookie=...` 真的问到账号，
   才交给 `ambient.login()`。空 cookie、验不过，一律当失败，绝不假装登录成功
   （2026-11-11 的教训：识别器「就绪」但缺密钥，界面看不出来）。
3. **格式统一**：cookie 交给 `lib/netease_auth` 归一成 `MUSIC_U=...`，
   和手填路径、播放链路读的是同一个入口。
4. **手填路保留**：扫码失败不堵死用户，原来的粘贴框一直能用。

接口来自 netease-api（默认 3003），三个端点：
    /login/qr/key           -> data.unikey
    /login/qr/create        -> data.qrurl / data.qrimg（data URL）
    /login/qr/check         -> code 800/801/802/803，成功时带 cookie
"""
from __future__ import annotations

import base64
import json
import time
import urllib.parse
import urllib.request

from lib import netease_auth

#: 扫码状态机：code -> 内部状态
_STATES = {
    800: "expired",   # 二维码过期，要换一张
    801: "wait",      # 还没扫
    802: "scanned",   # 扫了，等手机点确认
    803: "ok",        # 登录成功，cookie 就在同一个响应里
}


def _base(base: str | None = None) -> str:
    return (base or netease_auth.api_base()).rstrip("/")


def _get(url: str, timeout: float = 8.0) -> dict:
    """GET 一个 JSON。接口不通时抛 RuntimeError，让界面能说人话。"""
    request = urllib.request.Request(url, headers={"User-Agent": "pymss-console"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "ignore")
    except Exception as error:  # 统一翻译成一句可读的错
        raise RuntimeError(f"连不上网易云接口（{url}）：{error}") from error
    try:
        data = json.loads(raw or "{}")
    except ValueError as error:
        raise RuntimeError(f"网易云接口返回的不是 JSON：{raw[:120]}") from error
    return data if isinstance(data, dict) else {}


def available(base: str | None = None, timeout: float = 1.5) -> bool:
    """网易云接口（3003）在不在跑。不在就别让用户对着二维码发呆。"""
    try:
        _get(f"{_base(base)}/login/qr/key?timestamp={int(time.time() * 1000)}", timeout)
        return True
    except RuntimeError:
        return False


def start(base: str | None = None) -> dict:
    """开一次扫码：返回 key / qrurl / image（PNG 字节）。

    界面上要显示的是 image；qrurl 留着手动打开用。
    """
    stamp = int(time.time() * 1000)
    key_data = _get(f"{_base(base)}/login/qr/key?timestamp={stamp}")
    key = str(((key_data.get("data") or {}).get("unikey")) or "")
    if not key:
        raise RuntimeError("网易云没给出扫码 key，接口可能版本不对")
    created = _get(
        f"{_base(base)}/login/qr/create?key={urllib.parse.quote(key)}"
        f"&qrimg=true&timestamp={stamp}"
    )
    payload = created.get("data") or {}
    qrurl = str(payload.get("qrurl") or "")
    qrimg = str(payload.get("qrimg") or "")
    image = b""
    if qrimg.startswith("data:image"):
        try:
            image = base64.b64decode(qrimg.split(",", 1)[1])
        except (IndexError, ValueError):
            image = b""
    return {"key": key, "qrurl": qrurl, "image": image}


def check(key: str, base: str | None = None) -> dict:
    """问一次扫码结果。

    返回 ``{"state": wait|scanned|expired|ok, "message": 给用户看的一句话,
    "cookie": 归一后的 MUSIC_U}``。
    ``state=ok`` 且 cookie 为空，说明接口成功但没给 cookie —— 当失败，不糊弄。
    """
    stamp = int(time.time() * 1000)
    data = _get(
        f"{_base(base)}/login/qr/check?key={urllib.parse.quote(str(key))}"
        f"&timestamp={stamp}"
    )
    try:
        code = int(data.get("code"))
    except (TypeError, ValueError):
        code = -1
    state = _STATES.get(code, "error")
    message = str(data.get("message") or "").strip()
    cookie = netease_auth._normalize(str(data.get("cookie") or ""))
    if state == "ok" and not cookie:
        return {"state": "error", "cookie": "",
                "message": "扫码成功了但接口没给 cookie（可能服务版本太旧），改用手填"}
    if state == "error" and not message:
        message = f"扫码接口返回了看不懂的 code={code}"
    return {"state": state, "cookie": cookie, "message": message}


def account(cookie: str, base: str | None = None) -> dict:
    """用 cookie 确认真的是登录态，并取昵称/uid。

    网易云接口是**无状态**的：不带 cookie 问 `/login/status` 永远返回未登录，
    所以 cookie 必须拼进查询串（和 `netease_auth.logged_in()` 一个道理）。
    """
    token = netease_auth._normalize(cookie)
    if not token:
        return {"ok": False, "nickname": "", "uid": "", "reason": "cookie 是空的"}
    data = _get(
        f"{_base(base)}/login/status?cookie={urllib.parse.quote(token)}"
        f"&timestamp={int(time.time() * 1000)}"
    )
    body = data.get("data") if isinstance(data.get("data"), dict) else {}
    profile = body.get("profile") or data.get("profile") or {}
    account_info = body.get("account") or data.get("account") or {}
    uid = str(profile.get("userId") or account_info.get("id") or "")
    nickname = str(profile.get("nickname") or "")
    if not (profile or account_info):
        return {"ok": False, "nickname": "", "uid": "", "reason": "这个 cookie 没登上去"}
    return {"ok": True, "nickname": nickname, "uid": uid, "reason": ""}


def playlists(cookie: str, base: str | None = None) -> list[dict]:
    """当前账号的歌单列表（扫码后让用户挑一个，省掉手填歌单 ID）。"""
    token = netease_auth._normalize(cookie)
    info = account(token, base)
    if not info["ok"] or not info["uid"]:
        return []
    data = _get(
        f"{_base(base)}/user/playlist?uid={urllib.parse.quote(info['uid'])}"
        f"&limit=1000&timestamp={int(time.time() * 1000)}"
    )
    rows = (data.get("playlist") or []) if isinstance(data.get("playlist"), list) else []
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = str(row.get("id") or "")
        if not pid:
            continue
        out.append({
            "id": pid,
            "name": str(row.get("name") or "(未命名歌单)"),
            "count": int(row.get("trackCount") or 0),
        })
    return out
