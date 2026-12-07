"""Local filesystem persistence: atomic writes, restrictive permissions, corruption-tolerant reads."""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from utils.serialization import to_jsonable
from utils.time_utils import utcnow

log = logging.getLogger("reaper.storage")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")


class FileStore:
    def __init__(self, base: Path) -> None:
        self.base = Path(base)
        self._mkdir(self.base)

    @staticmethod
    def _mkdir(path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        os.chmod(path, 0o700)

    def path(self, rel: str) -> Path:
        p = (self.base / rel).resolve()
        if self.base.resolve() not in p.parents:
            raise ValueError(f"path escapes storage root: {rel}")
        return p

    def write_bytes(self, rel: str, data: bytes) -> Path:
        """Atomic: write temp file in the same dir, fsync, rename."""
        target = self.path(rel)
        self._mkdir(target.parent)
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, target)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        return target

    def write_text(self, rel: str, text: str) -> Path:
        return self.write_bytes(rel, text.encode("utf-8"))

    def write_json(self, rel: str, obj: Any) -> Path:
        return self.write_text(rel, json.dumps(to_jsonable(obj), indent=2, sort_keys=True) + "\n")

    def read_json(self, rel: str) -> tuple[Any | None, str]:
        """Returns (data, status) where status is ok | missing | corrupt. Corrupt files are quarantined."""
        p = self.path(rel)
        if not p.exists():
            return None, "missing"
        try:
            return json.loads(p.read_text(encoding="utf-8")), "ok"
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            quarantine = p.with_name(f"{p.name}.corrupt-{utcnow():%Y%m%dT%H%M%S}")
            try:
                os.replace(p, quarantine)
            except OSError:
                pass
            log.error("corrupt snapshot quarantined", extra={"event": "snapshot_corrupt",
                      "file": str(p), "error": str(exc)})
            return None, "corrupt"

    def dates(self, subdir: str) -> list[str]:
        d = self.path(subdir)
        if not d.exists():
            return []
        return sorted(f.stem for f in d.iterdir() if _DATE.match(f.name))

    def previous_findings(self, before_date: str) -> tuple[list[dict] | None, str | None, str | None]:
        """Latest readable findings snapshot strictly before ``before_date``.

        Returns (findings | None, snapshot date, note). Corrupt snapshots are skipped with a note.
        """
        note = None
        for d in reversed([x for x in self.dates("findings") if x < before_date]):
            data, status = self.read_json(f"findings/{d}.json")
            if status == "ok" and isinstance(data, dict) and isinstance(data.get("findings"), list):
                return data["findings"], d, note
            note = f"snapshot {d} was unreadable; fell back to an older baseline"
        return None, None, note or "no previous findings snapshot found"
