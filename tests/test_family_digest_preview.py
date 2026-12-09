"""Synthetic, networkless tests for the private seven-day Digest view."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from family_decisions import DecisionStore, ReviewRequired, load_preview
from family_digest_preview import build, render_html, render_text, write_private


NOW = datetime(2026, 12, 4, 23, 30, tzinfo=timezone.utc)  # 5 Dec in Stockholm


def activity(event, child='child-a', start='2026-12-05T12:00:00+01:00'):
    return {'child_id': child, 'source_calendar_id': 'calendar-a',
            'source_event_id': event, 'source_uid': 'uid-' + event,
            'original_title': 'Synthetic ' + event,
            'start': start, 'end': (datetime.fromisoformat(start) + timedelta(hours=1)).isoformat()}


class FamilyDigestPreviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.preview, self.state, self.output = (root / name for name in ('preview', 'state', 'output'))
        for path in (self.preview, self.state, self.output):
            path.mkdir(mode=0o700)
        self._preview('result.json', {'status': 'PASS', 'external_writes': 0,
                                      'source_reads': {'calendar-a': 'complete', 'target': 'complete'}})
        self._preview('display.json', {'timezone': 'Europe/Stockholm',
                                       'children': {'child-a': 'Child One', 'child-b': 'Child Two'},
                                       'calendars': {'calendar-a': 'Synthetic club'}})
        self.items([activity('one')])

    def _preview(self, name, value):
        file = self.preview / name
        file.write_text(json.dumps(value), encoding='utf-8')
        os.chmod(file, 0o600)

    def items(self, team, personal=(), uncertain=()):
        self._preview('private-review.json', {'team_activities': team,
                                               'activities': list(personal),
                                               'uncertain_candidates': list(uncertain)})

    def save(self, event, choice):
        rows = load_preview(self.preview)
        row = next(row for row in rows.values() if row['event'] == event)
        DecisionStore(self.state).save(row, choice, rows)

    def test_five_statuses_two_children_and_category_boundaries(self):
        team = [activity('plan'), activity('no', 'child-b'), activity('later'),
                activity('unset'), activity('review')]
        personal = [{**activity('personal', 'child-b'), 'child_ids': ['child-b']}]
        self.items(team, personal, uncertain=[activity('uncertain')])
        for event, choice in [('plan', 'Plan to attend'), ('no', 'Not attending'),
                              ('later', 'Decide later'), ('review', 'Plan to attend')]:
            self.save(event, choice)
        changed = [({**row, 'start': '2026-12-05T14:00:00+01:00',
                     'end': '2026-12-05T15:00:00+01:00'}
                    if row['source_event_id'] == 'review' else row) for row in team]
        self.items(changed, personal, uncertain=[activity('uncertain')])
        before = (self.state / 'family-decisions.json').read_bytes()
        with patch.object(socket.socket, 'connect', side_effect=AssertionError('network forbidden')):
            view = build(self.preview, self.state, NOW)
            write_private(view, self.output)
        text = render_text(view)
        html = render_html(view)
        for value in ('Plan to attend', 'Not attending', 'Decide later',
                      'No family decision', 'Review again', 'Child One', 'Child Two',
                      'Personally verified activity', 'Team activity — not yet confirmed',
                      'Needs your attention'):
            self.assertIn(value, text)
            self.assertIn(value, html)
        self.assertNotIn('Synthetic uncertain', text + html)
        self.assertIn('Official RSVP: not shown', text + html)
        self.assertEqual(view['activities'], 6)
        self.assertEqual(view['attention'], 4)
        self.assertEqual(len(view['days']), 7)
        self.assertEqual((self.state / 'family-decisions.json').read_bytes(), before)
        self.assertEqual(self.output.joinpath('digest.html').stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.output.joinpath('digest.txt').stat().st_mode & 0o777, 0o600)

    def test_disappeared_or_ambiguous_identity_never_inherits_decision(self):
        self.save('one', 'Plan to attend')
        self.items([])
        view = build(self.preview, self.state, NOW)
        self.assertEqual((view['activities'], view['missing']), (0, 1))
        self.assertIn('No activities.', render_text(view))
        self.assertIn('No activities in the next seven days.', render_text(view))
        self.assertIn('No activities in the next seven days.', render_html(view))
        self.assertIn('Review again', render_text(view))
        self.items([activity('one'), activity('one')])
        view = build(self.preview, self.state, NOW)
        self.assertEqual((view['activities'], view['missing']), (0, 1))
        self.assertNotIn('Plan to attend', render_text(view))

    def test_timezone_boundary_and_seven_day_window(self):
        self.items([activity('first', start='2026-12-04T23:30:00+00:00'),
                    activity('last', start='2026-12-10T23:30:00+00:00'),
                    activity('outside', start='2026-12-11T23:30:00+00:00')])
        view = build(self.preview, self.state, NOW)
        text = render_text(view)
        self.assertEqual(view['activities'], 2)
        self.assertIn('Synthetic first', text)
        self.assertIn('Synthetic last', text)
        self.assertNotIn('Synthetic outside', text)
        self.assertEqual(next(iter(view['days'])).isoformat(), '2026-12-05')

    def test_incomplete_or_written_preview_holds_without_output(self):
        for result in ({'status': 'HOLD', 'external_writes': 0,
                        'source_reads': {'calendar-a': 'failed'}},
                       {'status': 'PASS', 'external_writes': 1,
                        'source_reads': {'calendar-a': 'complete'}}):
            self._preview('result.json', result)
            with self.assertRaises(ReviewRequired):
                build(self.preview, self.state, NOW)
            self.assertEqual(list(self.output.iterdir()), [])

    def test_html_escapes_private_display_and_no_state_write(self):
        row = {**activity('one'), 'original_title': '<script>alert(1)</script>'}
        self.items([row])
        with patch.object(DecisionStore, '_write', side_effect=AssertionError('journal write forbidden')):
            view = build(self.preview, self.state, NOW)
        html = render_html(view)
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('<script>', html)
        self.assertFalse((self.state / 'family-decisions.json').exists())


if __name__ == '__main__':
    unittest.main()
