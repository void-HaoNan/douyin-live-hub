"""设置编辑会话：界面只操作待保存值，保存时一次校验、一次落盘。"""
from __future__ import annotations

from lib import settings


class SettingsSession:
    def __init__(self):
        self.original = settings.all()
        self.pending = {}

    def get(self, key: str):
        return self.pending.get(key, self.original.get(key, settings.SCHEMA[key]["default"]))

    def set(self, key: str, value) -> None:
        value = settings.validated_value(key, value)
        if value == self.original.get(key):
            self.pending.pop(key, None)
        else:
            self.pending[key] = value
        if key == "voice.context_profile":
            self._apply_profile(settings.apply_context_profile(value))
        elif key in settings.CONTEXT_DERIVED_KEYS:
            self.pending["voice.context_profile"] = "custom"
        if key == "voice.latency_profile":
            self._apply_profile(settings.apply_profile(value))
        elif key in settings.LATENCY_DERIVED_KEYS:
            self.pending["voice.latency_profile"] = "custom"
        if key in ("chat.frequency", "voice.context_profile"):
            from lib import reply_performance

            related = reply_performance.coupled_changes(key, value, self.original | self.pending)
            self._apply_profile(related)

    def _apply_profile(self, values: dict) -> None:
        for key, value in values.items():
            if value != self.original.get(key):
                self.pending[key] = value
            else:
                self.pending.pop(key, None)

    def changed_keys(self) -> list[str]:
        return sorted(self.pending)

    def save(self) -> list[str]:
        changed = settings.update_many(self.pending)
        self.pending.clear()
        self.original = settings.all()
        return changed

    def revert(self) -> None:
        self.pending.clear()

    def reset(self, keys) -> None:
        profile_keys = {"voice.context_profile", "voice.latency_profile"}
        for key in sorted(keys, key=lambda item: item in profile_keys):
            self.set(key, settings.SCHEMA[key]["default"])
