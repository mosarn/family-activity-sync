"""Synthetic RC scheduler over the staged demo, Family and schedule contracts.

No Google credentials or external clients are opened in this release candidate.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from demo_server import DemoApplication, install_demo_egress_guard
from family_calendar_demo import run_demo as run_family_demo
from family_rsvp import Hold
from v01_integration import load_family_bundle, run_due_once, due_jobs


def _private_dir(path: Path) -> Path:
    if path.is_symlink() or not path.is_dir() or path.stat().st_mode & 0o077:
        raise Hold('RC_PRIVATE_DIR_REQUIRED')
    return path


def run_tick(config_root: Path, journal_root: Path, now: datetime) -> dict:
    """Run only jobs due in the configured local minute, with durable reservation."""
    config_root = _private_dir(Path(config_root))
    journal_root = _private_dir(Path(journal_root))
    installation, google, sv, sp, family = load_family_bundle(config_root)
    if installation.mode != 'demo' or any(installation.writes.values()):
        raise Hold('RC_DEMO_ONLY')
    schedule_root = journal_root / 'schedule'
    schedule_root.mkdir(mode=0o700, exist_ok=True)
    _private_dir(schedule_root)

    def app():
        return DemoApplication(config_root, journal_root)

    def collect():
        demo = app()
        return {'invitations': len(demo.invitations), 'source': 'synthetic'}

    def family_job():
        result = run_family_demo(config_root / installation.components['family'], journal_root)
        return {'action': result['action'], 'readback': result['readback']}

    def digest():
        demo = app()
        status, _ = demo.form.page()
        if status != 200:
            raise Hold('RC_DIGEST_READBACK_UNVERIFIED')
        return {'manifest': 'SENT', 'rows': len(demo.invitations), 'sent': 'synthetic'}

    return run_due_once(installation, now, schedule_root,
                        {'collect': collect, 'family': family_job, 'digest': digest})


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--once', action='store_true', help='run the current scheduled minute once')
    parser.add_argument('--at', help='aware ISO timestamp; synthetic demo test only')
    args = parser.parse_args()
    if args.at and not args.once:
        parser.error('--at requires --once')
    if os.environ.get('FAS_MODE') != 'demo':
        raise SystemExit('RC_DEMO_ONLY')
    install_demo_egress_guard()
    root = Path(os.environ['FAS_CONFIG_ROOT'])
    journal = Path(os.environ['FAS_JOURNAL_ROOT'])
    installation, *_ = load_family_bundle(root)
    if installation.mode != 'demo' or any(installation.writes.values()):
        raise SystemExit('RC_DEMO_ONLY')
    if args.once:
        when = datetime.fromisoformat(args.at) if args.at else datetime.now(ZoneInfo(installation.timezone))
        if when.tzinfo is None:
            raise SystemExit('RC_CLOCK_UNVERIFIED')
        try:
            print(json.dumps(run_tick(root, journal, when), sort_keys=True))
        except Hold as exc:
            print(json.dumps({'status': 'HOLD', 'reason': str(exc)}))
            raise SystemExit(2) from None
        return
    last_minute = None
    while True:
        now = datetime.now(ZoneInfo(installation.timezone))
        key = now.strftime('%Y-%m-%dT%H:%M%z')
        if key != last_minute:
            last_minute = key
            if due_jobs(installation, now):
                try:
                    print(json.dumps(run_tick(root, journal, now), sort_keys=True), flush=True)
                except Hold as exc:
                    print(json.dumps({'status': 'HOLD', 'reason': str(exc)}), flush=True)
        time.sleep(5)


if __name__ == '__main__':
    main()
