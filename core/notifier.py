"""Sends a run summary to ntfy (https://ntfy.sh or a self-hosted server).

Configured per project in the YAML 'notifications.ntfy' section (overridable per environment);
server and token default to NTFY_URL / NTFY_TOKEN from .env.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone

from .checks import FAIL, OK, WARN, CheckResult
from .config import ConfigError

ICONS = {OK: "✔", WARN: "⚠", FAIL: "✘"}
_RANK = {OK: 0, WARN: 1, FAIL: 2}
_PRIORITY = {OK: 2, WARN: 3, FAIL: 4}          # ntfy: 1 min .. 5 max
_TAGS = {OK: "white_check_mark", WARN: "warning", FAIL: "rotating_light"}
_MAX_MESSAGE = 3800                             # ntfy turns messages > 4096 bytes into attachments


class NotifyError(Exception):
    pass


def _as_bool(v, default=True) -> bool:
    if v is None or v == "":
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "on")


class NtfyNotifier:
    def __init__(self, server: str, topic: str, token: str | None = None,
                 min_status: str = WARN, timeout: int = 10):
        self.server, self.topic = server.rstrip("/"), topic
        self.token, self.min_status, self.timeout = token or None, min_status, timeout

    @classmethod
    def from_config(cls, cfg: dict | None) -> "NtfyNotifier | None":
        """Builds a notifier from the resolved 'ntfy' section, or None if disabled/absent."""
        if not cfg or not _as_bool(cfg.get("enabled")):
            return None
        topic = str(cfg.get("topic") or "").strip()
        if not topic:
            raise ConfigError("notifications.ntfy: 'topic' is required when enabled")
        min_status = str(cfg.get("min_status") or WARN).upper()
        if min_status not in _RANK:
            raise ConfigError(f"notifications.ntfy: invalid min_status {min_status!r} (OK, WARN, FAIL)")
        return cls(
            server=cfg.get("server") or os.environ.get("NTFY_URL") or "https://ntfy.sh",
            topic=topic,
            token=cfg.get("token") or os.environ.get("NTFY_TOKEN"),
            min_status=min_status,
        )

    def send(self, project: str, environment: str, results: list[CheckResult],
             started_at: datetime | None = None) -> bool:
        """Publishes the summary if the overall status reaches min_status. Returns True if sent."""
        counts = {s: sum(r.status == s for r in results) for s in (OK, WARN, FAIL)}
        overall = FAIL if counts[FAIL] else WARN if counts[WARN] else OK
        if _RANK[overall] < _RANK[self.min_status]:
            return False

        ts = started_at or datetime.now(timezone.utc)
        ts_label = ts.strftime("%Y-%m-%d %H:%M UTC")
        lines = [f"Run: {ts_label}", f"{counts[OK]} OK, {counts[WARN]} WARN, {counts[FAIL]} FAIL"]
        lines += [f"{ICONS[r.status]} {r.name}: {r.summary}" for r in results if r.status != OK]
        message = "\n".join(lines)
        if len(message.encode("utf-8")) > _MAX_MESSAGE:
            message = message.encode("utf-8")[:_MAX_MESSAGE].decode("utf-8", "ignore") + "\n…"

        # JSON publishing (POST to the server root) keeps title/message UTF-8 safe
        payload = {
            "topic": self.topic,
            "title": f"{project} / {environment}: {overall}",
            "message": message,
            "priority": _PRIORITY[overall],
            "tags": [_TAGS[overall], project, environment],
        }
        req = urllib.request.Request(
            self.server, data=json.dumps(payload).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json"},
        )
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout):
                pass
        except urllib.error.HTTPError as exc:
            raise NotifyError(f"ntfy returned HTTP {exc.code}: {exc.read(200).decode('utf-8', 'ignore')}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise NotifyError(f"ntfy unreachable: {exc}") from exc
        return True
