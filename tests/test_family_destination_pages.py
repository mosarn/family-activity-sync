"""Offline destination inventory tests; no Google API or credentials."""
from __future__ import annotations

from pathlib import Path

import pytest

from family_calendar import load_config
from family_rsvp import Hold
from v01_integration import GoogleFamilyTransport

CONFIG = Path(__file__).resolve().parents[1] / 'config/examples/family.example.json'


class Response:
    def __init__(self, value):
        self.value = value
    def execute(self, **kwargs):
        assert kwargs == {'num_retries': 0}
        return self.value


class PagedReader:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []
    def events(self):
        return self
    def list(self, **kwargs):
        self.calls.append(kwargs)
        return Response(self.pages[len(self.calls) - 1])


def transport(pages, *, maximum=250):
    reader = PagedReader(pages)
    value = GoogleFamilyTransport(load_config(CONFIG), reader, None,
                                  installation=object(), maximum=maximum)
    return value, reader


@pytest.mark.parametrize('page', ({}, {'items': []}))
def test_empty_destination_is_complete(page):
    value, reader = transport([page])
    assert value.list_events() == ()
    assert len(reader.calls) == 1
    assert reader.calls[0]['showDeleted'] is True
    assert 'timeMin' not in reader.calls[0] and 'timeMax' not in reader.calls[0]


def test_one_full_page_without_token_is_complete():
    value, reader = transport([{'items': [{'id': f'event-{i}'} for i in range(250)]}])
    rows = value.list_events()
    assert len(rows) == 250 and len(reader.calls) == 1
    assert rows[0]['status'] == 'confirmed' and rows[0]['location'] == ''


def test_multiple_pages_keep_query_and_cancelled_or_all_day_events():
    pages = [
        {'nextPageToken': 'next-1'},
        {'items': [{'id': 'one'}], 'nextPageToken': 'next-2'},
        {'items': [{'id': 'cancelled', 'status': 'cancelled'},
                   {'id': 'all-day', 'start': {'date': '2030-11-23'},
                    'end': {'date': '2030-11-24'}}]},
    ]
    value, reader = transport(pages)
    rows = value.list_events()
    assert [row['id'] for row in rows] == ['one', 'cancelled', 'all-day']
    assert rows[1]['status'] == 'cancelled'
    assert rows[2]['start'] == {'date': '2030-11-23'}
    assert [call.get('pageToken') for call in reader.calls] == [None, 'next-1', 'next-2']
    assert all({k: v for k, v in call.items() if k != 'pageToken'} == reader.calls[0]
               for call in reader.calls)


@pytest.mark.parametrize('page', (None, [], {'items': None},
                                     {'items': [{'summary': 'missing id'}]},
                                     {'items': [{'id': 'one', 'start': None}]}))
def test_invalid_destination_response_holds(page):
    value, _ = transport([page])
    with pytest.raises(Hold, match='^FAMILY_DESTINATION_INCOMPLETE$'):
        value.list_events()


def test_repeated_token_and_duplicate_id_hold():
    for pages in (
        [{'items': [], 'nextPageToken': 'same'},
         {'items': [], 'nextPageToken': 'same'}],
        [{'items': [{'id': 'same'}], 'nextPageToken': 'next'},
         {'items': [{'id': 'same'}]}],
    ):
        value, _ = transport(pages)
        with pytest.raises(Hold, match='^FAMILY_DESTINATION_INCOMPLETE$'):
            value.list_events()


def test_incomplete_final_page_never_returns_first_page():
    value, reader = transport([
        {'items': [{'id': 'first'}], 'nextPageToken': 'next'},
        {'items': None},
    ])
    with pytest.raises(Hold, match='^FAMILY_DESTINATION_INCOMPLETE$'):
        value.list_events()
    assert len(reader.calls) == 2


def test_unfinished_fortieth_page_holds():
    value, reader = transport([{'items': [], 'nextPageToken': f'next-{i}'}
                               for i in range(40)])
    with pytest.raises(Hold, match='^FAMILY_DESTINATION_INCOMPLETE$'):
        value.list_events()
    assert len(reader.calls) == 40
