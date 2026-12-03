"""Exact team-code display checks; no provider, Google or calendar writes."""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from family_calendar import Config, SourceRule, UnclassifiedSource, activity_from_event
from family_cli import _team_activity_rows, preview
from family_overview import render_overview
from google_readonly import CALENDAR_ONLY_SCOPES


START = datetime.fromisoformat('2030-11-23T17:00:00+01:00')
END = datetime.fromisoformat('2030-11-23T18:00:00+01:00')
SOURCE_A = 'club-a@example.invalid'
SOURCE_B = 'club-b@example.invalid'
SHARED = 'shared@example.invalid'


def rule(calendar, child, team):
    return SourceRule(calendar, child, 'Svenskalag', ('Träning ',), ('Match:',),
                      team=team)


def grouped_rule(calendar, child, team, group):
    return SourceRule(calendar, child, 'SportAdmin', ('Träning ',), ('Match:',),
                      team=team, group=group)


def candidate(calendar, child, title, reason='PERSONAL_RELEVANCE_UNVERIFIED'):
    return UnclassifiedSource(calendar, 'event', 'uid', child, reason, title,
                              START, END, 'Club', 'Synthetic Hall')


def config(*rules):
    return Config('family@example.invalid', 'Europe/Stockholm',
                  ('parent@example.invalid',), tuple(rules))


def test_exact_codes_from_correct_calendar_and_child_are_display_only():
    family = config(rule(SOURCE_A, 'child-a', 'F2017'),
                    rule(SOURCE_B, 'child-b', 'P2014'))
    sources = (candidate(SOURCE_A, 'child-a', 'Träning F2017 - club'),
               candidate(SOURCE_B, 'child-b', 'Match: P2014 vs team'))
    team, other = _team_activity_rows(family, sources)
    assert len(team) == 2 and not other
    assert [(row['child_id'], row['team']) for row in team] == [
        ('child-a', 'F2017'), ('child-b', 'P2014')]
    assert all(row['action'] == 'NOT_CONFIRMED' for row in team)
    assert all(row['start'] == START.isoformat() for row in team)


def test_substrings_extensions_wrong_source_and_wrong_child_remain_uncertain():
    family = config(rule(SOURCE_A, 'child-a', 'F2017'))
    sources = tuple(candidate(SOURCE_A, 'child-a', title) for title in (
        'Träning XF2017', 'Träning F2017A', 'Träning F20170',
        'Träning F2017-2', 'Träning F2017/P2014')) + (
        candidate(SOURCE_B, 'child-a', 'Träning F2017'),
        candidate(SOURCE_A, 'child-b', 'Träning F2017'),
        candidate(SOURCE_A, 'child-a', 'Inställd F2017',
                  'CANCELLED_TITLE_UNBOUND'))
    team, other = _team_activity_rows(family, sources)
    assert not team and len(other) == len(sources)
    assert [row.reason for row in other] == [row.reason for row in sources]


def test_shared_calendar_uses_unique_code_and_ambiguous_team_stays_hold():
    family = config(rule(SHARED, 'child-a', 'F2017'),
                    rule(SHARED, 'child-b', 'P2014'))
    sources = (candidate(SHARED, None, 'Träning F2017', 'CHILD_TO_CONFIRM'),
               candidate(SHARED, None, 'Match F2017/P2014', 'CHILD_TO_CONFIRM'),
               candidate(SHARED, 'child-b', 'Träning F2017',
                         'CHILD_TO_CONFIRM'))
    team, other = _team_activity_rows(family, sources)
    assert len(team) == 1 and team[0]['child_id'] == 'child-a'
    assert len(other) == 2 and all(row.reason == 'CHILD_TO_CONFIRM' for row in other)
    duplicated = config(rule(SHARED, 'child-a', 'F2017'),
                        rule(SHARED, 'child-b', 'F2017'))
    team, other = _team_activity_rows(duplicated, sources[:1])
    assert not team and other == list(sources[:1])


def test_real_p14_code_is_supported_but_textual_group_is_not_guessed():
    family = config(rule(SOURCE_A, 'child-b', 'P14'),
                    rule(SHARED, 'child-a', 'LT9 Vit'))
    rows = (candidate(SOURCE_A, 'child-b', 'Match: P14 - synthetic'),
            candidate(SHARED, None, 'Träning - LT9 Vit', 'CHILD_TO_CONFIRM'))
    team, other = _team_activity_rows(family, rows)
    assert len(team) == 1 and team[0]['child_id'] == 'child-b'
    assert len(other) == 1 and other[0].reason == 'CHILD_TO_CONFIRM'


def test_configured_text_group_matches_only_exact_source_child_and_phrase():
    family = config(grouped_rule(SHARED, 'child-a', 'Gymnastics', 'LT9 Vit'),
                    grouped_rule(SHARED, 'child-b', 'Gymnastics', 'LT10 Blå'))
    rows = (candidate(SHARED, None, 'Träning - LT9 Vit', 'CHILD_TO_CONFIRM'),
            candidate(SHARED, 'child-b', 'Träning - LT9 Vit', 'CHILD_TO_CONFIRM'),
            candidate(SOURCE_A, 'child-a', 'Träning - LT9 Vit'),
            candidate(SHARED, None, 'Träning - LT9 Vita', 'CHILD_TO_CONFIRM'),
            candidate(SHARED, None, 'Träning - LT9 Vit Blå', 'CHILD_TO_CONFIRM'),
            candidate(SHARED, None, 'Träning - LT9 Vit-2', 'CHILD_TO_CONFIRM'))
    team, other = _team_activity_rows(family, rows)
    assert len(team) == 1 and team[0]['child_id'] == 'child-a'
    assert team[0]['group'] == 'LT9 Vit' and team[0]['action'] == 'NOT_CONFIRMED'
    assert len(other) == 5
    duplicate = config(grouped_rule(SHARED, 'child-a', 'Gymnastics', 'LT9 Vit'),
                       grouped_rule(SHARED, 'child-b', 'Gymnastics', 'LT9 Vit'))
    assert _team_activity_rows(duplicate, rows[:1]) == ([], list(rows[:1]))


def test_unknown_group_activity_type_is_separate_and_never_personal():
    family = config(grouped_rule(SHARED, 'child-a', 'Gymnastics', 'LT9 Vit'))
    sources = tuple(candidate(SHARED, None, title, 'TITLE_UNCLASSIFIED')
                    for title in ('Uppvisning - LT9 Vit', 'Tävling - LT9 Vit'))
    team, other = _team_activity_rows(family, sources)
    assert not other and len(team) == 2
    assert all(row['activity_type'] == 'UNSUPPORTED' for row in team)
    assert all(row['reason'] == 'TEAM_ACTIVITY_TYPE_UNSUPPORTED' for row in team)
    html = render_overview({'status': 'PASS'},
        {'activities': [], 'team_activities': team, 'unclassified': []},
        'en', ((SHARED, 'ical_subscription'),), (('child-a', 'Synthetic Child'),))
    assert 'Team activities – not yet confirmed (2)' in html
    assert 'activity type is unsupported' in html
    assert 'personal participation is not confirmed' in html


def test_unclassified_title_retains_time_and_place_for_team_view():
    family = config(rule(SOURCE_A, 'child-a', 'F2017'))
    event = {'id': 'event', 'iCalUID': 'uid', 'summary': 'Samling F2017',
             'status': 'confirmed', 'start': {'dateTime': START.isoformat()},
             'end': {'dateTime': END.isoformat()}, 'location': 'Synthetic Hall'}
    source = activity_from_event(family, SOURCE_A, event, allow_unclassified=True)
    assert isinstance(source, UnclassifiedSource)
    assert source.reason == 'TITLE_UNCLASSIFIED'
    team, other = _team_activity_rows(family, (source,))
    assert len(team) == 1 and not other
    assert team[0]['location'] == 'Synthetic Hall'


def test_html_separates_personal_team_and_other_and_escapes_text():
    team = {'child_id': 'child-a', 'source_calendar_id': SOURCE_A,
            'original_title': 'Träning F2017 <script>',
            'start': START.isoformat(), 'end': END.isoformat(),
            'location': 'Synthetic Hall', 'action': 'NOT_CONFIRMED',
            'reason': 'TEAM_ACTIVITY_NOT_CONFIRMED'}
    html = render_overview(
        {'status': 'PASS', 'uncertain_candidates': 2,
         'team_activities': 1, 'other_uncertain_candidates': 1},
        {'activities': [], 'team_activities': [team], 'unclassified': []},
        'en', ((SOURCE_A, 'ical_subscription'),),
        (('child-a', 'Synthetic Child'),))
    assert 'Personally verified activities' in html
    assert 'Team activities – not yet confirmed (1)' in html
    assert 'Other uncertain candidates (1)' in html
    assert 'personal participation is not confirmed' in html
    assert 'Not confirmed' in html and 'Synthetic Child' in html
    assert '2030-11-23 17:00' in html and 'Synthetic Hall' in html
    assert '<script>' not in html and '&lt;script&gt;' in html
    assert SOURCE_A not in html


def test_preview_pipeline_keeps_team_rows_out_of_plan(tmp_path):
    private = tmp_path / 'private'; private.mkdir(mode=0o700)
    example = Path(__file__).resolve().parents[1] / 'config/examples/family.example.yaml'
    data = yaml.safe_load(example.read_text())
    data['memberships'][0]['team'] = 'F2017'
    source = private / 'family.yaml'
    source.write_text(yaml.safe_dump(data, sort_keys=False)); source.chmod(0o600)
    token = private / 'google-reader-token.json'
    token.write_text(json.dumps({'scopes': list(CALENDAR_ONLY_SCOPES)})); token.chmod(0o600)
    calendar = data['sources']['google_calendars'][0]['calendar_id']
    services = SimpleNamespace(gmail_sender=None, calendar_writer=None,
        gmail_reader=None, provider_for=None, calendar_reader=object())

    def fake_tick(config_root, journal_root, now, clients, *, family_preview_out):
        family_preview_out.update(
            source_reads={'google_calendar': 'complete', 'family_target': 'complete'},
            sources=(), actions=(), invitation_count=0,
            unclassified=(candidate(calendar, 'child-a', 'Träning F2017'),
                          candidate(calendar, 'child-a', 'Träning F2017A')))
        return {'family': {'writes': 0}}

    with patch('family_cli.run_live_tick', side_effect=fake_tick):
        result = preview(source, private / 'preview-1', services=services, now=START)
    assert result['status'] == 'PASS' and result['selected_for_plan'] == 0
    assert result['uncertain_candidates'] == 2
    assert result['team_activities'] == 1 and result['other_uncertain_candidates'] == 1
    assert result['actions'] == {key: 0 for key in ('CREATE','UPDATE','REUSE','CANCEL','HOLD')}
    assert result['external_writes'] == 0 and result['calendar_actions_executed'] == 0
    details = json.loads((private / 'preview-1/private-review.json').read_text())
    assert len(details['team_activities']) == 1
    assert len(details['uncertain_candidates']) == 1
    html = (private / 'preview-1/overview.html').read_text()
    assert 'Team activities – not yet confirmed (1)' in html
    assert 'Other uncertain candidates (1)' in html


def test_group_preview_pipeline_is_display_only_and_zero_writes(tmp_path):
    private = tmp_path / 'private'; private.mkdir(mode=0o700)
    example = Path(__file__).resolve().parents[1] / 'config/examples/family.example.yaml'
    data = yaml.safe_load(example.read_text())
    data['memberships'][0]['team'] = 'Gymnastics'
    data['memberships'][0]['group'] = 'LT9 Vit'
    source = private / 'family.yaml'
    source.write_text(yaml.safe_dump(data, sort_keys=False)); source.chmod(0o600)
    token = private / 'google-reader-token.json'
    token.write_text(json.dumps({'scopes': list(CALENDAR_ONLY_SCOPES)})); token.chmod(0o600)
    calendar = data['sources']['google_calendars'][0]['calendar_id']
    services = SimpleNamespace(gmail_sender=None, calendar_writer=None,
        gmail_reader=None, provider_for=None, calendar_reader=object())

    def fake_tick(config_root, journal_root, now, clients, *, family_preview_out):
        family_preview_out.update(
            source_reads={'google_calendar': 'complete', 'family_target': 'complete'},
            sources=(), actions=(), invitation_count=0,
            unclassified=(candidate(calendar, 'child-a', 'Uppvisning - LT9 Vit',
                                    'TITLE_UNCLASSIFIED'),))
        return {'family': {'writes': 0}}

    with patch('family_cli.run_live_tick', side_effect=fake_tick):
        result = preview(source, private / 'preview-group', services=services, now=START)
    assert result['status'] == 'PASS' and result['selected_for_plan'] == 0
    assert result['team_activities'] == 1 and result['other_uncertain_candidates'] == 0
    assert result['external_writes'] == result['calendar_actions_executed'] == 0
    assert result['actions'] == {key: 0 for key in ('CREATE','UPDATE','REUSE','CANCEL','HOLD')}
    details = json.loads((private / 'preview-group/private-review.json').read_text())
    assert details['team_activities'][0]['activity_type'] == 'UNSUPPORTED'
    assert details['team_activities'][0]['reason'] == 'TEAM_ACTIVITY_TYPE_UNSUPPORTED'
    html = (private / 'preview-group/overview.html').read_text()
    assert 'Team activities – not yet confirmed (1)' in html
    assert 'activity type is unsupported' in html
