"""Offline family.yaml compilation into the existing private JSON schemas."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

import yaml

from family_yaml import FamilyYamlError, compile_family, render_family
from v01_integration import load_family_bundle


EXAMPLE = Path(__file__).resolve().parents[1] / 'config/examples/family.example.yaml'


class FamilyYamlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = yaml.safe_load(EXAMPLE.read_text())

    def file(self, data=None):
        path = self.root / 'family.yaml'
        path.write_text(yaml.safe_dump(self.data if data is None else data, sort_keys=False))
        path.chmod(0o600)
        return path

    def test_new_family_existing_schema_and_read_only(self):
        names = render_family(self.file(), self.root / 'generated')
        self.assertEqual(set(names), {'installation.json', 'google-readonly.json', 'family.json'})
        installation, google, sv, sp, family = load_family_bundle(self.root / 'generated')
        self.assertEqual(installation.mode, 'read_only')
        self.assertFalse(installation.provider_inspection)
        self.assertEqual(installation.communication_language, 'en')
        self.assertFalse(any(installation.writes.values()))
        self.assertEqual(google.sources, ())
        self.assertIsNone(sv); self.assertIsNone(sp)
        self.assertIsNone(family.sources[0].team_id)
        self.assertEqual((self.root / 'generated').stat().st_mode & 0o777, 0o700)
        self.assertTrue(all(p.stat().st_mode & 0o777 == 0o600 for p in (self.root / 'generated').iterdir()))

    def test_team_change_keeps_identity_and_never_fabricates_verification(self):
        before = compile_family(self.file())
        changed = copy.deepcopy(self.data)
        changed['memberships'][0]['team'] = 'U13'
        changed['memberships'][0]['watch']['training_prefixes'] = ['Practice ']
        after = compile_family(self.file(changed))
        self.assertEqual(before['installation.json']['children'], after['installation.json']['children'])
        self.assertEqual(before['family.json']['sources'][0]['calendar_id'],
                         after['family.json']['sources'][0]['calendar_id'])
        self.assertNotIn('team_id', after['family.json']['sources'][0])
        self.assertEqual(after['family.json']['sources'][0]['team'], 'U13')
        self.assertEqual(after['family.json']['sources'][0]['training_prefixes'], ['Practice '])

    def test_group_passes_from_yaml_to_loaded_source_without_writer_authority(self):
        data = copy.deepcopy(self.data)
        data['memberships'][0]['group'] = 'LT9 Vit'
        compiled = compile_family(self.file(data))
        self.assertEqual(compiled['family.json']['sources'][0]['group'], 'LT9 Vit')
        render_family(self.file(data), self.root / 'grouped')
        installation, _, _, _, family = load_family_bundle(self.root / 'grouped')
        self.assertEqual(family.sources[0].group, 'LT9 Vit')
        self.assertEqual(installation.mode, 'read_only')
        self.assertFalse(any(installation.writes.values()))

    def test_unknown_child_duplicate_source_and_secret_key_hold(self):
        for mutate in (
            lambda d: d['memberships'][0].update(child='other-child'),
            lambda d: d['sources']['google_calendars'].append(copy.deepcopy(d['sources']['google_calendars'][0])),
            lambda d: d.update(token='synthetic-secret'),
            lambda d: d['memberships'][0].update(child=['child-a']),
        ):
            data = copy.deepcopy(self.data); mutate(data)
            with self.assertRaises(FamilyYamlError): compile_family(self.file(data))

    def test_provider_inspection_requires_separate_exact_bindings(self):
        data = copy.deepcopy(self.data)
        data['check_personal_invitations'] = True
        data['memberships'][0]['provider'] = 'svenskalag'
        data['memberships'][0]['invitation_source'] = 'mail-a'
        data['memberships'][0]['provider_team_id'] = 'team-a'
        data['sources']['gmail_invitations'] = [{'id': 'mail-a', 'provider': 'svenskalag',
                                                 'sender_address': 'club@example.invalid'}]
        with self.assertRaises(FamilyYamlError): compile_family(self.file(data))

    def test_provider_mode_uses_exact_private_team_bindings(self):
        data = copy.deepcopy(self.data)
        data['check_personal_invitations'] = True
        data['children'].append({'id': 'child-b', 'name': 'Child B'})
        data['sources']['gmail_invitations'] = [
            {'id': 'mail-a', 'provider': 'svenskalag', 'sender_address': 'sv@example.invalid'},
            {'id': 'mail-b', 'provider': 'sportadmin', 'sender_address': 'sp@example.invalid'}]
        data['memberships'][0].update(provider='svenskalag', invitation_source='mail-a',
                                      provider_team_id='sv-team')
        data['memberships'].append({'id': 'child-b-team', 'child': 'child-b',
            'organization': 'Example Club B', 'team': 'Group B', 'provider': 'sportadmin',
            'calendar_source': 'club-events', 'invitation_source': 'mail-b',
            'provider_team_id': 'sp-team', 'watch': {'training_prefixes': ['Group B '],
                                                   'match_prefixes': []}})
        data['provider_bindings'] = {'svenskalag': 'sv.json', 'sportadmin': 'sp.json',
                                     'form_base': 'https://forms.example.invalid'}
        sv = {'timezone': 'Europe/Stockholm', 'svenskalag_teams': [
            {'team_id': 'sv-team', 'child_id': 'child-a', 'child_name': 'Child A',
             'sender': 'sv@example.invalid', 'hosts': ['sv.example.invalid']}]}
        sp = {'timezone': 'Europe/Stockholm', 'sportadmin_teams': [
            {'team_id': 'sp-team', 'child_id': 'child-b', 'child_name': 'Child B',
             'member_name': 'Synthetic Member', 'sender': 'sp@example.invalid',
             'hosts': ['sp.example.invalid'], 'route_prefix': '/calling'}]}
        for name, value in (('sv.json', sv), ('sp.json', sp)):
            path = self.root / name; path.write_text(json.dumps(value)); path.chmod(0o600)
        render_family(self.file(data), self.root / 'generated')
        installation, _, loaded_sv, loaded_sp, family = load_family_bundle(self.root / 'generated')
        self.assertTrue(installation.provider_inspection)
        self.assertFalse(any(installation.writes.values()))
        self.assertEqual(len(loaded_sv.teams), 1); self.assertEqual(len(loaded_sp.teams), 1)
        self.assertEqual({r.team_id for r in family.sources}, {'sv-team', 'sp-team'})
        wrong = copy.deepcopy(data)
        wrong['memberships'][0]['provider_team_id'] = 'other-team'
        with self.assertRaises(FamilyYamlError): compile_family(self.file(wrong))
        wrong = copy.deepcopy(data)
        wrong['sources']['gmail_invitations'][0]['sender_address'] = 'other@example.invalid'
        with self.assertRaises(FamilyYamlError): compile_family(self.file(wrong))

    def test_calendar_only_private_url_and_explicit_children(self):
        data = copy.deepcopy(self.data)
        data['children'].append({'id': 'child-b', 'name': 'Child B'})
        (self.root / 'feed.url').write_text('https://feed.example.invalid/calendar.ics\n')
        (self.root / 'feed.url').chmod(0o600)
        data['sources']['direct_ical'] = [{'id': 'shared-feed', 'url_file': 'feed.url',
            'children': ['child-a', 'child-b'], 'category_children': {'Shared': ['child-a', 'child-b']}}]
        rendered = compile_family(self.file(data))
        self.assertEqual(rendered['family.json']['calendar_only_sources'][0]['children'],
                         ['child-a', 'child-b'])
        self.assertNotIn('url_file', json.dumps(rendered))
        render_family(self.root / 'family.yaml', self.root / 'generated')
        self.assertEqual(len(load_family_bundle(self.root / 'generated')[4].calendar_only_sources), 1)

    def test_no_overwrite_and_invalid_ics_url_hold(self):
        path = self.file()
        render_family(path, self.root / 'generated')
        with self.assertRaises(FamilyYamlError): render_family(path, self.root / 'generated')
        data = copy.deepcopy(self.data)
        (self.root / 'feed.url').write_text('http://feed.example.invalid/calendar.ics')
        (self.root / 'feed.url').chmod(0o600)
        data['sources']['direct_ical'] = [{'id': 'feed', 'url_file': 'feed.url', 'children': ['child-a']}]
        with self.assertRaises(FamilyYamlError): render_family(self.file(data), self.root / 'another')
        self.assertFalse((self.root / 'another').exists())


if __name__ == '__main__':
    unittest.main()
