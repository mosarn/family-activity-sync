"""Synthetic Calendar API transport on the existing private demo journal volume."""
from __future__ import annotations

import json
import os
from pathlib import Path

from family_rsvp import Hold, _write
from demo_server import install_demo_egress_guard
from family_calendar import (FamilyJournal, activity_from_event, execute_one,
                             load_config, plan)


class SyntheticCalendar:
    def __init__(self, root: Path, calendar_id: str):
        self.root = Path(root)
        if not self.root.is_dir() or self.root.is_symlink() or self.root.stat().st_mode & 0o077:
            raise Hold("FAMILY_PRIVATE_JOURNAL_REQUIRED")
        self.path = self.root / "synthetic-calendar.json"
        self.calendar_id = calendar_id
        self.writes = 0
        self.reads = 0

    def list_events(self):
        self.reads += 1
        if not self.path.exists():
            return ()
        if self.path.is_symlink() or self.path.stat().st_mode & 0o077:
            raise Hold("FAMILY_SYNTHETIC_STATE_UNVERIFIED")
        try:
            data = json.loads(self.path.read_text())
            if not isinstance(data, list) or any(not isinstance(v, dict) for v in data):
                raise ValueError
            return tuple(data)
        except (OSError, ValueError):
            raise Hold("FAMILY_SYNTHETIC_STATE_UNVERIFIED") from None

    def get_exact(self, event_id):
        self.reads += 1
        matches = [v for v in self.list_events() if v.get("id") == event_id]
        return matches[0] if len(matches) == 1 else None

    def _put(self, events):
        _write(self.path, list(events))

    def create_once(self, event_id, payload):
        events = self.list_events()
        if any(v.get("id") == event_id for v in events):
            raise Hold("FAMILY_DUPLICATE_CREATE")
        self.writes += 1
        self._put((*events, {"id": event_id, "etag": "synthetic-1",
                             "calendar_id": self.calendar_id, "status": "confirmed", **payload}))

    def update_exact(self, event_id, etag, payload):
        events = self.list_events()
        matches = [v for v in events if v.get("id") == event_id and v.get("etag") == etag]
        if len(matches) != 1:
            raise Hold("FAMILY_ETAG_MISMATCH")
        next_etag = "synthetic-" + str(int(etag.split("-")[-1]) + 1)
        self.writes += 1
        self._put(tuple(({**v, **payload, "etag": next_etag} if v.get("id") == event_id else v)
                        for v in events))

    def cancel_exact(self, event_id, etag):
        events = self.list_events()
        if len([v for v in events if v.get("id") == event_id and v.get("etag") == etag]) != 1:
            raise Hold("FAMILY_ETAG_MISMATCH")
        self.writes += 1
        self._put(tuple(({**v, "status": "cancelled"} if v.get("id") == event_id else v)
                        for v in events))


def run_demo(config_path: Path, journal_root: Path):
    config = load_config(config_path)
    root = Path(journal_root)
    if not root.is_dir() or root.is_symlink() or root.stat().st_mode & 0o077:
        raise Hold("FAMILY_PRIVATE_JOURNAL_REQUIRED")
    family_root = root / "family_calendar"
    if not family_root.exists():
        family_root.mkdir(mode=0o700)
    transport = SyntheticCalendar(family_root, config.family_calendar_id)
    journal_root = family_root / "intents"
    if not journal_root.exists():
        journal_root.mkdir(mode=0o700)
    journal = FamilyJournal(journal_root)
    source = activity_from_event(config, config.sources[0].calendar_id, {
        "id": "synthetic-ical-occurrence-001",
        "iCalUID": "synthetic-ical-uid-001@example.invalid",
        "status": "confirmed", "summary": "Träning i Exempelhallen",
        "start": {"dateTime": "2026-12-02T17:00:00+01:00"},
        "end": {"dateTime": "2026-12-02T18:00:00+01:00"},
        "location": "Exempelhallen",
    })
    actions = plan(config, (source,), transport.list_events(),
                   source_complete=True, destination_complete=True,
                   family_journal=journal)
    if len(actions) != 1:
        raise Hold("FAMILY_DEMO_PLAN_INVALID")
    action = actions[0]
    if action.operation == "CREATE":
        execute_one(config, source, action, transport, journal,
                    source_complete=True, destination_complete=True)
    elif action.operation != "REUSE":
        raise Hold("FAMILY_DEMO_HOLD")
    return {"status": "PASS", "action": action.operation,
            "writes": transport.writes, "readback": "VERIFIED_COMMITTED" if action.operation == "CREATE" else "EXACT_COPY",
            "external_writes": 0}


def main():
    if os.environ.get("FAS_MODE") != "demo":
        raise SystemExit(2)
    install_demo_egress_guard()
    try:
        result = run_demo(Path("/app/demo/family.example.json"),
                          Path(os.environ["FAS_JOURNAL_ROOT"]))
    except Exception:
        print(json.dumps({"status": "HOLD", "reason": "FAMILY_DEMO_UNAVAILABLE"}))
        raise SystemExit(2) from None
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
