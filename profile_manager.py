"""Project profile persistence and Kitsu project auto-matching."""

from __future__ import annotations

import copy
import json
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class ProjectProfile:
    """Saved workspace configuration linked optionally to a Kitsu project."""

    id: str = ""
    name: str = "Default"
    kitsu_project_id: str = ""
    kitsu_project_name: str = ""
    copy_from: str = ""
    paste_to: str = ""
    mirror_enabled: bool = False
    mirror_to: str = ""
    consistent_path: bool = False
    dailies: bool = False
    deep_qc: bool = False
    scan_types: list[str] = field(default_factory=lambda: ["mov", "mp4", "exr", "dpx"])
    kitsu_targets: list[dict[str, str]] = field(default_factory=list)
    upload_mp4: bool = True
    burnin_slate: bool = False
    overwrite: str = "if_newer"
    verify: bool = True
    hash_kind: str = "xxhash64"
    auto_threads: bool = True
    threads: int = 8
    bandwidth_mb_s: int = 0
    quick_fetch_task: str = ""
    quick_fetch_statuses: list[str] = field(default_factory=list)
    quick_fetch_assignees: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProjectProfile:
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        prof = cls(**valid)
        if not prof.id:
            prof.id = uuid.uuid4().hex[:8]
        if not prof.name:
            prof.name = prof.kitsu_project_name or "Unnamed"
        return prof

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ProfileManager:
    """In-memory and JSON-serializable manager for project profiles."""

    def __init__(self, profiles: list[dict[str, Any]] | None = None, active_id: str = ""):
        self._profiles: list[ProjectProfile] = []
        self._active_id: str = active_id or ""
        if profiles:
            for item in profiles:
                if isinstance(item, dict):
                    self._profiles.append(ProjectProfile.from_dict(item))
        if self._active_id and not self.get(self._active_id):
            self._active_id = self._profiles[0].id if self._profiles else ""

    @property
    def active_id(self) -> str:
        return self._active_id

    @active_id.setter
    def active_id(self, value: str) -> None:
        if not value or self.get(value):
            self._active_id = value

    def list_profiles(self) -> list[ProjectProfile]:
        return list(self._profiles)

    def get(self, profile_id: str) -> ProjectProfile | None:
        for p in self._profiles:
            if p.id == profile_id:
                return p
        return None

    def find_by_name(self, name: str) -> ProjectProfile | None:
        key = (name or "").strip().lower()
        if not key:
            return None
        for p in self._profiles:
            if p.name.strip().lower() == key:
                return p
        return None

    def find_by_project_id(self, project_id: str) -> ProjectProfile | None:
        pid = (project_id or "").strip()
        if not pid:
            return None
        for p in self._profiles:
            if p.kitsu_project_id.strip() == pid:
                return p
        return None

    def create(self, name: str, data: dict[str, Any] | None = None) -> ProjectProfile:
        payload = copy.deepcopy(data or {})
        payload["id"] = uuid.uuid4().hex[:8]
        payload["name"] = (name or "").strip() or "New Profile"
        prof = ProjectProfile.from_dict(payload)
        self._profiles.append(prof)
        self._active_id = prof.id
        return prof

    def update(self, profile_id: str, data: dict[str, Any]) -> ProjectProfile | None:
        prof = self.get(profile_id)
        if not prof:
            return None
        for key, val in data.items():
            if key in ProjectProfile.__dataclass_fields__ and key != "id":
                setattr(prof, key, copy.deepcopy(val))
        return prof

    def delete(self, profile_id: str) -> bool:
        for idx, p in enumerate(self._profiles):
            if p.id == profile_id:
                self._profiles.pop(idx)
                if self._active_id == profile_id:
                    self._active_id = self._profiles[0].id if self._profiles else ""
                return True
        return False

    def migrate_project_presets(self, presets: dict[str, dict[str, Any]]) -> int:
        """Convert legacy `_project_presets` dict into ProjectProfile entries once."""
        if not isinstance(presets, dict):
            return 0
        added = 0
        for pid, raw in presets.items():
            if not isinstance(raw, dict):
                continue
            if self.find_by_project_id(pid):
                continue
            pname = str(raw.get("project_name") or pid).strip() or pid
            prof = ProjectProfile.from_dict(
                {
                    "id": uuid.uuid4().hex[:8],
                    "name": pname,
                    "kitsu_project_id": str(pid),
                    "kitsu_project_name": pname,
                    "copy_from": str(raw.get("copy_from") or ""),
                    "paste_to": str(raw.get("paste_to") or ""),
                    "mirror_enabled": bool(raw.get("mirror_enabled", False)),
                    "mirror_to": str(raw.get("mirror_to") or ""),
                    "consistent_path": bool(raw.get("consistent_path", False)),
                    "dailies": bool(raw.get("dailies", False)),
                    "deep_qc": bool(raw.get("deep_qc", False)),
                    "scan_types": list(raw.get("scan_types") or ["mov", "mp4", "exr", "dpx"]),
                    "kitsu_targets": copy.deepcopy(raw.get("kitsu_targets") or []),
                }
            )
            self._profiles.append(prof)
            added += 1
        return added

    def export_state(self) -> dict[str, Any]:
        return {
            "active_id": self._active_id,
            "profiles": [p.to_dict() for p in self._profiles],
        }

    def export_file(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.export_state(), indent=2), encoding="utf-8")

    def import_file(self, path: str | Path) -> int:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        items = data.get("profiles") if isinstance(data, dict) else data
        if not isinstance(items, list):
            return 0
        added = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            existing = self.find_by_name(name)
            if existing:
                self.update(existing.id, item)
            else:
                self.create(name or "Imported", item)
                added += 1
        return added
