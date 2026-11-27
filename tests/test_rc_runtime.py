import json
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from family_rsvp import Hold
from rc_runtime import run_tick
from v01_integration import load_family_bundle


EXAMPLES = Path(__file__).resolve().parents[1] / 'config' / 'examples'


class ReleaseCandidateRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='fas-rc-test-')
        self.addCleanup(self.tmp.cleanup)
        self.private = Path(self.tmp.name)
        self.config = self.private / 'config'
        self.journal = self.private / 'journal'
        self.config.mkdir(mode=0o700)
        self.journal.mkdir(mode=0o700)
        for name in ('installation', 'google-readonly', 'svenskalag',
                     'sportadmin', 'family', 'private-access', 'demo'):
            dest = self.config / (name + '.json')
            shutil.copyfile(EXAMPLES / (name + '.example.json'), dest)
            dest.chmod(0o600)

    def _at(self, minute):
        return datetime.fromisoformat('2026-11-22T' + minute + ':00+01:00')

    def test_full_synthetic_schedule_and_replay(self):
        self.assertEqual(load_family_bundle(self.config)[0].mode, 'demo')
        self.assertEqual(run_tick(self.config, self.journal, self._at('05:59')), {})
        self.assertEqual(run_tick(self.config, self.journal, self._at('06:00'))['collect']['invitations'], 2)
        self.assertEqual(run_tick(self.config, self.journal, self._at('06:20'))['family']['action'], 'CREATE')
        self.assertEqual(run_tick(self.config, self.journal, self._at('07:00'))['digest']['manifest'], 'SENT')
        self.assertEqual(json.loads((self.journal / 'schedule' / 'schedule-2026-11-22-digest.json').read_text())['phase'], 'COMMITTED')
        with self.assertRaisesRegex(Hold, 'SCHEDULE_NO_RETRY'):
            run_tick(self.config, self.journal, self._at('07:00'))
        next_day = datetime.fromisoformat('2026-11-23T06:20:00+01:00')
        self.assertEqual(run_tick(self.config, self.journal, next_day)['family']['action'], 'REUSE')

    def test_writer_flag_fails_closed(self):
        path = self.config / 'installation.json'
        data = json.loads(path.read_text())
        data['writes']['gmail_send'] = True
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(Hold, 'INSTALLATION_CONFIG_INVALID'):
            run_tick(self.config, self.journal, self._at('06:00'))
        self.assertEqual(list(self.journal.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
