"""选歌打分：从一堆搜索候选里挑出「用户点的这一首」。

规则照搬 RVC 翻唱插件 `source_router.pick_best_song`（2026-11-14 用户要求
「直接参考/照抄」），原因是那套规则已经被验证过：硬条件先淘汰，再按权重打分，
最后有 50 分门槛——**没有能确认的版本就不唱**，绝不拿一首无关的歌顶替。

以前中台用的是 `resolver.score_candidate`：+100 完全一致 / +70 包含 / +55 差一字 /
否则 -20，然后无条件取第一条。歌名一旦脏了（「一下晴天」「起风了 谢谢」），
所有候选都并列 -20，排序等于按搜索顺序取第一条 —— 这就是「唱的和点的不符」。

打分表（与原实现一致）：
    +100 标题与歌名完全一致
     +88 去掉版本后缀后一致（「小幸运 (翻唱)」→「小幸运」）
     +70 歌名包含在标题里（剩余 ≤12 字）
     +65 歌名包含在去后缀标题里（剩余 ≤8 字）
     +62 只差一个字（异体字）
     +45 歌手精确命中（用户没点歌手时不给）
     +25 命中了用户点名的版本词
     -30 用户没点名却拿到 live/dj/remix/现场/演唱会
     -45 用户没点名歌手时的翻唱/改编版（原唱优先）
     -40 时长不足 60 秒的试听/片段
      +3 时长正常（≥120 秒）的完整曲目
门槛：最高分 < 50 → 不匹配。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

#: 命中门槛：最高分低于这个就认为「没有能确认的版本」
MIN_SCORE = 50.0

_NON_WORD_RE = re.compile(r"[\W_]+", re.UNICODE)

_COMPACT_ACCOMPANIMENT_WORDS = (
    "伴奏", "纯享", "纯音乐", "消音", "无人声",
    "offvocal", "instrumental", "karaoke", "dj版",
)

_COVER_VERSION_WORDS = (
    "翻唱", "cover", "深情版", "女声版", "男声版", "童声版", "钢琴版", "吉他版",
    "dj版", "remix", "慢速", "加速", "降调", "升调", "片段", "剪辑", "8d",
    "抖音", "翻自", "原唱",
)

_ARTIST_SPLIT_RE = re.compile(r"[、/&,，;；]|\bfeat\.?\b|\bx\b", re.IGNORECASE)

#: 状态 → 给用户看的一句话
STATUS_TEXT = {
    "ok": "",
    "empty": "没搜到《%s》",
    "no_match": "没找到能确认的《%s》，换一首或者带上歌手名试试",
    "only_accompaniment": "只有伴奏版《%s》，没法翻唱",
}


@dataclass
class SongCandidate:
    """一个候选：标题、歌手、时长，可能还带别名（版本说明）。"""

    id: str
    name: str
    artists: str = ""
    duration_ms: int = 0
    alias: str = ""
    source: str = ""
    raw: Any = None
    score: float = field(default=0.0, compare=False)


@dataclass
class MatchStats:
    total: int = 0
    excluded: int = 0
    matched: int = 0


def normalize_text(value: Any) -> str:
    """去掉标点与空白、转小写，得到用于比较的紧凑文本。"""
    return _NON_WORD_RE.sub("", str(value or "").casefold())


def is_accompaniment(*texts: Any) -> bool:
    """标题/别名里是否带「伴奏类」标记（没人声，翻唱只会出静音）。"""
    joined = "".join(str(text or "") for text in texts)
    compact = re.sub(r"\s+", "", joined.casefold())
    if any(word in compact for word in _COMPACT_ACCOMPANIMENT_WORDS):
        return True
    return bool(re.search(r"(?<![a-z])inst(?![a-z])", joined.casefold()))


def is_cover_version(*texts: Any) -> bool:
    """标题/别名是否带「翻唱或改编版本」标记。

    「原唱」也算：网易云上大量「晴天 (原唱 周杰伦)」其实是别人翻唱的，
    标题里写「原唱」只是标注原唱是谁。
    """
    joined = "".join(str(text or "") for text in texts)
    compact = re.sub(r"\s+", "", joined.casefold())
    return any(word in compact for word in _COVER_VERSION_WORDS)


def _alias_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        return " / ".join(str(item).strip() for item in value if str(item).strip())
    return ""


def candidate_from_dict(song: dict, source: str = "") -> SongCandidate | None:
    """把 {id,name,artist/artists,duration,alias} 形状的 dict 变成候选。"""
    if not isinstance(song, dict):
        return None
    song_id = str(song.get("id") or song.get("hash") or song.get("songmid") or "").strip()
    name = str(song.get("name") or song.get("title") or "").strip()
    if not song_id or not name:
        return None
    alias = _alias_text(song.get("alias") or song.get("alia") or song.get("tns") or "")
    try:
        duration = int(song.get("duration") or song.get("duration_ms") or 0)
    except (TypeError, ValueError):
        duration = 0
    return SongCandidate(
        id=song_id,
        name=name,
        artists=str(song.get("artists") or song.get("artist") or "").strip(),
        duration_ms=duration,
        alias=alias,
        source=source or str(song.get("source") or ""),
        raw=song,
    )


def _strip_version_markers(name: Any) -> str:
    """把标题里的版本后缀去掉：「小幸运 (翻唱)」→「小幸运」。"""
    text = str(name or "")
    text = re.sub(r"[（(\[【][^）)\]】]*[）)\]】]", "", text)
    for word in _COVER_VERSION_WORDS:
        text = re.sub(word, "", text, flags=re.IGNORECASE)
    return text.strip()


def _artist_matches(candidate_artists: str, wanted: str) -> bool:
    """歌手是否命中：按分隔符切开逐个比，标点保留，避免「周杰伦.」冒充「周杰伦」。"""
    if not wanted:
        return False
    wanted_text = re.sub(r"\s+", "", str(wanted)).casefold()
    for part in _ARTIST_SPLIT_RE.split(str(candidate_artists or "")):
        text = re.sub(r"\s+", "", part).casefold()
        if not text:
            continue
        if text == wanted_text:
            return True
        if wanted_text in text and len(text) - len(wanted_text) <= 8:
            return True
    return False


def _one_char_apart(left: str, right: str) -> bool:
    """只差一个字也算同一首（异体字：千千阙歌 / 千千阕歌）。"""
    if len(left) != len(right) or len(left) < 3:
        return False
    return sum(1 for a, b in zip(left, right) if a != b) <= 1


def pick_best_song(
    candidates: list, query: str, artist: str = ""
) -> tuple[SongCandidate | None, str, MatchStats]:
    """挑歌。返回 (候选或 None, 状态, 统计)；状态见 STATUS_TEXT。"""
    stats = MatchStats(total=len(candidates))
    usable = [c for c in candidates if isinstance(c, SongCandidate)]
    if not usable:
        return None, "empty", stats

    normalized_query = normalize_text(query)
    normalized_artist = normalize_text(artist)
    if not normalized_query:
        stats.matched = 1
        return usable[0], "ok", stats

    user_versions = [w for w in _COVER_VERSION_WORDS if w in normalized_query]
    scored: list[tuple[float, int, SongCandidate]] = []
    excluded = 0
    for index, candidate in enumerate(usable):
        name_norm = normalize_text(f"{candidate.name} {candidate.alias}")
        stripped_norm = normalize_text(_strip_version_markers(candidate.name))

        if is_accompaniment(candidate.name, candidate.alias):
            excluded += 1
            continue

        if normalized_artist and not _artist_matches(candidate.artists, artist):
            continue

        if user_versions and not any(word in name_norm for word in user_versions):
            continue

        title_norm = normalize_text(candidate.name)
        if normalized_query == title_norm:
            score = 100.0
        elif stripped_norm == normalized_query:
            score = 88.0
        elif normalized_query in title_norm and len(title_norm) - len(normalized_query) <= 12:
            score = 70.0
        elif _one_char_apart(title_norm, normalized_query):
            score = 62.0
        elif normalized_query in stripped_norm and len(stripped_norm) - len(normalized_query) <= 8:
            score = 65.0
        else:
            continue

        if normalized_artist and _artist_matches(candidate.artists, artist):
            score += 45.0

        if user_versions and any(word in name_norm for word in user_versions):
            score += 25.0

        live_dj_remix = (
            re.search(r"(?<![a-z])(live|dj|remix|inst)", name_norm)
            or re.search(r"[（(\[]\s*(dj|remix)", candidate.name, re.IGNORECASE)
            or any(word in candidate.name for word in ("现场", "演唱会", "音乐会", "翻唱", "翻自"))
        )
        if live_dj_remix and not any(word in user_versions for word in ("live", "dj", "remix")):
            score -= 30.0

        if not normalized_artist and is_cover_version(candidate.name, candidate.alias):
            score -= 45.0

        duration = candidate.duration_ms or 0
        if 0 < duration < 60000:
            score -= 40.0
        elif duration >= 120000:
            score += 3.0

        candidate.score = score
        scored.append((score, index, candidate))

    stats.excluded = excluded
    if not scored:
        return None, "only_accompaniment" if excluded else "no_match", stats

    scored.sort(key=lambda item: (-item[0], item[1]))
    best_score, _index, best = scored[0]
    if best_score < MIN_SCORE:
        stats.matched = 0
        return None, "no_match", stats
    stats.matched = 1
    return best, "ok", stats


def status_text(status: str, song: str) -> str:
    """把状态翻成给用户看的一句话。"""
    template = STATUS_TEXT.get(status) or "《%s》没拿到"
    return template % song if "%s" in template else template


def top_scores(candidates: list, limit: int = 3) -> str:
    """排好序的前几名，调试/日志用：``100:晴天-周杰伦 | 70:晴天-某翻唱``。"""
    ranked = sorted(
        [c for c in candidates if isinstance(c, SongCandidate)],
        key=lambda c: -getattr(c, "score", 0.0),
    )[:limit]
    return " | ".join(
        f"{getattr(c, 'score', 0.0):.0f}:{c.name}-{c.artists or '?'}"
        for c in ranked
    )
