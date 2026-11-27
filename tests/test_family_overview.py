"""Static Family plan view; synthetic data only, no network or writes."""
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from family_calendar import Activity, _projection, load_config
from family_overview import render_overview


CALENDARS = (('private-source@example.invalid', 'google'),)
CHILDREN = (('child-a', 'Synthetic Child A'),
            ('child-b', 'Synthetic Child B'))


def row(action='CREATE', *, title='Training synthetic', child_ids=('child-a',),
        reason='NO_MATCH_COMPLETE', description='Synthetic note', identity='synthetic-id'):
    return {'action': action, 'reason': reason,
            'source_identity': 'private-source@example.invalid:' + identity,
            'source_calendar_id': 'private-source@example.invalid',
            'child_ids': list(child_ids), 'original_title': title,
            'start': '2030-11-23T17:00:00+01:00',
            'end': '2030-11-23T18:00:00+01:00',
            'location': 'Synthetic Hall',
            'projection': {'summary': 'Family training', 'description': description}}


def test_groups_existing_proposed_and_review_with_clear_no_write_notice():
    detail = {'activities': [row('REUSE'), row('CREATE'),
                             row('HOLD', reason='DESTINATION_AMBIGUOUS')],
              'unclassified': []}
    page = render_overview({'status': 'PASS'}, detail, 'en', CALENDARS, CHILDREN)
    assert 'Already in Family Calendar (1)' in page
    assert 'Suggested calendar changes (1)' in page
    assert 'Needs review (1)' in page
    assert 'No calendar changes were made.' in page
    assert 'An existing Family copy cannot be matched exactly.' in page
    assert '2030-11-23 17:00' in page
    assert 'Synthetic Hall' in page
    assert 'Calendar 1' in page
    assert 'No matching Family copy was found; creation is proposed.' in page
    assert 'Needs review</td>' not in page
    assert '@media(max-width:700px)' in page
    assert 'name="viewport"' in page
    assert 'data-label="Planned action"' in page
    assert 'private-source@example.invalid' not in page


def test_exact_copy_reason_and_swedish_proposal_are_understandable():
    detail = {'activities': [row('REUSE', reason='EXACT_COPY'),
                             row('CREATE', identity='second')], 'unclassified': []}
    english = render_overview({'status': 'PASS'}, detail, 'en', CALENDARS, CHILDREN)
    swedish = render_overview({'status': 'PASS'}, detail, 'sv', CALENDARS, CHILDREN)
    assert 'already has an exact Family copy' in english
    assert 'redan en exakt familjekopia' in swedish
    assert 'skapande föreslås' in swedish


def test_one_and_two_children_are_visible_as_two_activities():
    detail = {'activities': [row(child_ids=('child-a',)),
                             row(child_ids=('child-a', 'child-b'), identity='second')],
              'unclassified': []}
    page = render_overview({'status': 'PASS'}, detail, 'en', CALENDARS, CHILDREN)
    assert 'Synthetic Child A, Synthetic Child B' in page
    assert page.count('<tr>') == 3  # one table heading, two activities
    assert 'Suggested calendar changes (2)' in page


def test_verified_meeting_time_stays_separate_from_activity_time():
    path = Path(__file__).resolve().parents[1] / 'config/examples/family.example.json'
    config = load_config(path)
    source = Activity(config.sources[0].calendar_id, 'synthetic-event',
        'synthetic-uid@example.invalid', config.sources[0].child_id,
        'Träning syntetisk', 'TRAINING',
        datetime.fromisoformat('2030-11-23T17:00:00+01:00'),
        datetime.fromisoformat('2030-11-23T18:00:00+01:00'),
        'Synthetic Hall', 'Samling: Exempelhallen kl 16:45')
    for language, meeting in (('en', 'Meeting time: 16:45'),
                              ('sv', 'Samlingstid: 16:45')):
        projected = _projection(replace(config, communication_language=language), source)
        item = row(description=projected['description'])
        page = render_overview({'status': 'PASS'},
            {'activities': [item], 'unclassified': []}, language,
            CALENDARS, CHILDREN)
        assert meeting in page
        assert '2030-11-23 17:00' in page
        assert '2030-11-23 18:00' in page
        assert ('No calendar changes were made.' if language == 'en'
                else 'Inga kalenderändringar har utförts.') in page


def test_unclassified_and_incomplete_read_are_explicit_holds():
    detail = {'activities': [], 'unclassified': [
        {'source_calendar_id': CALENDARS[0][0], 'child_id': 'child-a',
         'original_title': 'Assembly synthetic',
         'start': {'dateTime': '2030-11-23T16:00:00+01:00'},
         'end': {'dateTime': '2030-11-23T16:30:00+01:00'},
         'location': 'Synthetic Hall', 'reason': 'TITLE_UNCLASSIFIED'}]}
    page = render_overview({'status': 'PASS'}, detail, 'en', CALENDARS, CHILDREN)
    assert 'Needs review (1)' in page
    assert 'Activity type could not be confirmed.' in page
    assert 'Assembly synthetic' in page
    incomplete = render_overview({'status': 'HOLD',
        'reason': 'CALENDAR_READ_INCOMPLETE'},
        {'activities': [], 'unclassified': []}, 'en', CALENDARS, CHILDREN)
    assert 'The read was incomplete.' in incomplete
    assert 'Calendar source was not read completely.' in incomplete
    assert 'Suggested calendar changes (0)' in incomplete


def test_html_escapes_private_source_text_and_uses_no_external_links():
    page = render_overview({'status': 'PASS'},
        {'activities': [row(title='<script>bad()</script>',
                            description='<img src=x onerror=bad()>')],
         'unclassified': []}, 'en', CALENDARS, CHILDREN)
    assert '<script>' not in page and '<img' not in page
    assert '&lt;script&gt;' in page and '&lt;img' in page
    assert 'private-source@example.invalid' not in page
    assert 'http://' not in page and 'https://' not in page
