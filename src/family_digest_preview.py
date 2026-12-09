"""Private, read-only seven-day Family Digest preview.

This module reads a complete Family preview and the Family Decisions journal.
It has no scheduler, mail, provider, Calendar or OSA integration.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from html import escape
import os
from pathlib import Path

from family_decisions import (DecisionStore, ReviewRequired, _private_dir,
                              load_display, load_preview, readable_time, status)


ATTENTION = frozenset({'No family decision', 'Decide later', 'Review again'})


def build(preview: Path, state: Path, now: datetime) -> dict:
    if now.tzinfo is None:
        raise ReviewRequired('TIMEZONE_REQUIRED')
    rows = load_preview(preview)
    display = load_display(preview, rows)
    entries = DecisionStore(state).load()  # Never reconcile: that writes the journal.
    zone = display['zone']
    first = now.astimezone(zone).date()
    dates = [first + timedelta(days=offset) for offset in range(7)]
    days = {day: [] for day in dates}
    for row in rows.values():
        start = datetime.fromisoformat(row['start'].replace('Z', '+00:00')).astimezone(zone)
        if start.date() not in days:
            continue
        current = status(row, entries)
        choice = 'Review again' if current.startswith('Review again') else current
        days[start.date()].append({
            'child': display['children'][row['child']],
            'category': row['category'], 'title': row['title'],
            'source': display['calendars'][row['source']],
            'time': readable_time(row, zone), 'choice': choice,
            'sort_time': start.isoformat(),
        })
    for items in days.values():
        items.sort(key=lambda item: (item['child'], item['sort_time'], item['title']))
    # A missing or ambiguous identity is never silently attached to a current row.
    missing = 0
    for key, entry in entries.items():
        if key in rows:
            continue
        try:
            saved_day = datetime.fromisoformat(entry['start'].replace('Z', '+00:00')).astimezone(zone).date()
        except (KeyError, AttributeError, ValueError):
            raise ReviewRequired('DECISIONS_INVALID') from None
        if saved_day in days:
            missing += 1
    attention = sum(item['choice'] in ATTENTION for items in days.values() for item in items)
    return {'zone': str(zone), 'days': days, 'missing': missing,
            'attention': attention, 'activities': sum(map(len, days.values()))}


def render_text(view: dict) -> str:
    lines = ['Family Daily Digest | next seven days',
             f"Time zone: {view['zone']}",
             'Private family planning only. Official RSVP: not shown.']
    if not view['activities']:
        lines += ['', 'No activities in the next seven days.']
    if view['attention'] or view['missing']:
        lines += ['', 'Needs your attention']
        for day, items in view['days'].items():
            for item in items:
                if item['choice'] in ATTENTION:
                    lines.append(f"{day.isoformat()} | {item['child']} | {item['title']} | {item['choice']}")
        if view['missing']:
            lines.append(f"{view['missing']} previously saved activity identity/identities no longer in the complete preview: Review again.")
    lines.append('')
    for day, items in view['days'].items():
        lines.append(day.strftime('%A %d %B %Y'))
        if not items:
            lines.append('  No activities.')
        previous_child = None
        for item in items:
            if item['child'] != previous_child:
                lines.append('  ' + item['child'])
                previous_child = item['child']
            category = ('Personally verified activity' if item['category'] == 'personal'
                        else 'Team activity — not yet confirmed')
            lines += [f"    {item['title']}",
                      f"      {item['time']} | {category}",
                      f"      Source: {item['source']}",
                      f"      Family planning: {item['choice']} | Official RSVP: not shown"]
    return '\n'.join(lines) + '\n'


def render_html(view: dict) -> str:
    parts = ['<!doctype html><html lang="en"><head><meta charset="utf-8">',
             '<meta name="viewport" content="width=device-width, initial-scale=1">',
             '<meta name="referrer" content="same-origin">',
             '<title>Family Daily Digest</title><style>body{font:16px system-ui;',
             'max-width:850px;margin:2rem auto;padding:0 1rem}article{border:1px solid #ccc;',
             'padding:1rem;margin:.75rem 0}.attention{background:#fff2d6;padding:1rem}',
             '</style></head><body><h1>Family Daily Digest</h1>',
             '<p>Next seven days · Time zone: ', escape(view['zone']), '</p>',
             '<p>Private family planning only. Official RSVP: not shown.</p>']
    if not view['activities']:
        parts.append('<p>No activities in the next seven days.</p>')
    if view['attention'] or view['missing']:
        parts.append('<section class="attention"><h2>Needs your attention</h2><ul>')
        for day, items in view['days'].items():
            for item in items:
                if item['choice'] in ATTENTION:
                    parts += ['<li>', escape(day.isoformat()), ' · ', escape(item['child']),
                              ' · ', escape(item['title']), ' · ', escape(item['choice']), '</li>']
        if view['missing']:
            parts += ['<li>', str(view['missing']),
                      ' previously saved activity identity/identities no longer in the complete preview: Review again.</li>']
        parts.append('</ul></section>')
    for day, items in view['days'].items():
        parts += ['<section><h2>', escape(day.strftime('%A %d %B %Y')), '</h2>']
        if not items:
            parts.append('<p>No activities.</p>')
        previous_child = None
        for item in items:
            if item['child'] != previous_child:
                parts += ['<h3>', escape(item['child']), '</h3>']
                previous_child = item['child']
            category = ('Personally verified activity' if item['category'] == 'personal'
                        else 'Team activity — not yet confirmed')
            parts += ['<article><h4>', escape(item['title']),
                      '</h4><p>', escape(item['time']), ' · ', category,
                      '</p><p>Source: ', escape(item['source']),
                      '</p><p>Family planning: ', escape(item['choice']),
                      '<br>Official RSVP: not shown</p></article>']
        parts.append('</section>')
    parts.append('</body></html>')
    return ''.join(parts)


def write_private(view: dict, output: Path) -> None:
    output = _private_dir(output)
    if output.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        raise ReviewRequired('OUTPUT_OUTSIDE_REPO_REQUIRED')
    files = {'digest.html': render_html(view), 'digest.txt': render_text(view)}
    if any((output / name).exists() or (output / name).is_symlink() for name in files):
        raise ReviewRequired('OUTPUT_EXISTS')
    for name, body in files.items():
        fd = os.open(output / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())


def main() -> None:
    parser = argparse.ArgumentParser(description='Private read-only Family Digest preview')
    parser.add_argument('--preview', type=Path, required=True)
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        view = build(args.preview, args.state, datetime.now(timezone.utc))
        write_private(view, args.output)
    except (ReviewRequired, ValueError, OSError) as exc:
        code = str(exc) if isinstance(exc, ReviewRequired) else 'PREVIEW_FAILED'
        parser.exit(2, f'HOLD {code}\n')
    print(f"PASS activities={view['activities']} attention={view['attention']} missing={view['missing']} external_writes=0")


if __name__ == '__main__':
    main()
