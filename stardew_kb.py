"""星露谷本地知识库检索：解说时把相关事实喂给模型，别让它瞎编。

语料是 fandom 扒下来的英文 wikitext（见 stardew_kb_build.py）。解说输出仍是中文，
模型读英文事实、用自己的话说，不会串词。索引按 pages.jsonl 的 mtime 自动重建。
"""
from __future__ import annotations

import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
KB_DIR = os.path.join(HERE, "data", "stardew_kb")
PAGES = os.path.join(KB_DIR, "pages.jsonl")
INDEX = os.path.join(KB_DIR, "index.json")

_TOKEN = re.compile(r"[a-z0-9']+")
_STOP = {"the", "and", "of", "is", "in", "to", "a", "an", "for", "on", "with",
         "it", "as", "at", "by", "or", "from", "be", "are", "was", "you", "your"}


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN.findall((text or "").lower())
            if len(t) >= 2 and t not in _STOP]


class Knowledge:
    def __init__(self, path: str = PAGES):
        self.path = path
        self._rows: list[dict] | None = None
        self._postings: dict[str, list[int]] = {}
        self._mtime = 0.0

    def load(self) -> list[dict]:
        if self._rows is not None:
            return self._rows
        try:
            self._mtime = os.path.getmtime(self.path)
        except OSError:
            self._mtime = 0.0
        by_title: dict[str, dict] = {}
        try:
            with open(self.path, encoding="utf-8") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except Exception:
                        continue
                    if not row.get("title") or not row.get("text"):
                        continue
                    body = row["text"].strip()
                    # 跳转页和只有几个字的残页没信息量，别进索引
                    if len(body) < 60 or body.lower().startswith("redirect"):
                        continue
                    key = row["title"].lower()
                    old = by_title.get(key)
                    if old is None or float(row.get("fetched_at") or 0) > float(old.get("fetched_at") or 0):
                        by_title[key] = row
        except OSError:
            pass
        rows = sorted(by_title.values(), key=lambda r: float(r.get("fetched_at") or 0), reverse=True)
        for index, row in enumerate(rows):
            row["_id"] = index
        self._rows = rows
        self._build_index()
        return rows

    def _build_index(self) -> None:
        if self._load_index() is not None:
            return
        postings: dict[str, list[int]] = {}
        for row in self._rows or []:
            rid = row["_id"]
            for token in set(_tokens(row.get("title") or "")):
                postings.setdefault(token, []).append(rid)
            for token in set(_tokens(row.get("text") or "")):
                postings.setdefault(token, []).append(rid)
        self._postings = postings
        try:
            os.makedirs(os.path.dirname(INDEX), exist_ok=True)
            tmp = INDEX + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump({"mtime": self._mtime, "n": len(self._rows or []),
                           "postings": postings}, handle, ensure_ascii=False)
            os.replace(tmp, INDEX)
        except OSError:
            pass

    def _load_index(self):
        try:
            with open(INDEX, encoding="utf-8") as handle:
                data = json.load(handle)
            if float(data.get("mtime") or 0) == self._mtime and int(data.get("n") or -1) == len(self._rows or []):
                self._postings = data.get("postings") or {}
                return self._postings
        except Exception:
            pass
        return None

    def search(self, query: str, limit: int = 3) -> list[dict]:
        tokens = _tokens(query)
        if not tokens:
            return []
        rows = self.load()
        cand: dict[int, int] = {}
        for token in tokens:
            for rid in self._postings.get(token, ()):
                cand[rid] = cand.get(rid, 0) + 1
        if len(cand) < limit:
            for row in rows:
                hay = ((row.get("title") or "") + " " + (row.get("text") or "")).lower()
                if any(t in hay for t in tokens):
                    cand.setdefault(row["_id"], 0)
        scored = []
        for rid, hits in cand.items():
            row = rows[rid]
            title = (row.get("title") or "").lower()
            text = (row.get("text") or "").lower()
            score = hits * 2.0
            for token in tokens:
                if token in title:
                    score += 8
                if token in text:
                    score += 1.5
            if score:
                scored.append((score, rid))
        scored.sort(key=lambda item: item[0], reverse=True)
        out = []
        for score, rid in scored[:limit]:
            row = rows[rid]
            out.append({"title": row.get("title"), "url": row.get("url"),
                        "text": (row.get("text") or "")[:600], "score": round(score, 2)})
        return out

    def context_for(self, state: dict | None, event: str = "", limit: int = 2) -> str:
        """按当前游戏状态挑相关事实：地点、村民、季节，加上事件里的关键词。"""
        state = state or {}
        parts = [str(state.get("location") or ""), str(state.get("season") or "")]
        for npc in state.get("npcs") or []:
            parts.append(str((npc or {}).get("name") or ""))
        parts.append(str(event or ""))
        query = " ".join(p for p in parts if p)
        hits = self.search(query, limit=limit)
        if not hits:
            return ""
        try:
            import stardew_names
            named = stardew_names.title_zh
        except Exception:
            named = lambda text: text  # noqa: E731
        return "；".join("《%s》%s" % (named(h["title"]), h["text"][:180]) for h in hits)
