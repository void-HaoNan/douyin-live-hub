from __future__ import annotations

import hashlib
import uuid


def viewer_key(platform: str, uid: str) -> str:
    platform = str(platform or "").strip().lower()
    uid = str(uid or "").strip()
    return f"{platform}:{uid}" if platform and uid and uid != "0" else ""


def track_key(platform: str, media_id: str) -> str:
    platform = str(platform or "").strip().lower()
    media_id = str(media_id or "").strip()
    return f"{platform}:{media_id}" if platform and media_id else ""


def media_key(platform: str, media_id: str, song: str = "", artist: str = "") -> str:
    platform = str(platform or "").strip().lower()
    media_id = str(media_id or "").strip()
    if platform and media_id:
        return track_key(platform, media_id)
    name = " ".join(str(song or "").strip().lower().split())
    singer = " ".join(str(artist or "").strip().lower().split())
    if not name and not singer:
        return ""
    digest = hashlib.sha256(f"{name}|{singer}".encode()).hexdigest()[:16]
    return f"{platform or 'unknown'}:unresolved:{digest}"


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"
