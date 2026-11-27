"""Bounded, read-only HTTPS iCalendar collection for calendar-only sources.

The unfolding, time checks and duplicate handling follow A03's existing
family_scout reader. This module has no club-specific identity or title rules.
Unsupported recurrence syntax holds the whole source rather than dropping an
event from a supposedly complete read.
"""
from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
import re
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from family_calendar import (CalendarOnlyActivity, CalendarOnlySource, Config,
                             calendar_only_activity, calendar_only_identity)
from family_rsvp import Hold


MAX_FEED_BYTES = 2_000_000
MAX_EVENTS = 5000
MAX_OCCURRENCES = 1000
MAX_ACTIVITIES = 5000
MAX_SCAN_DAYS = 3650
WEEKDAYS = {name: number for number, name in enumerate(('MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU'))}


@dataclass(frozen=True, repr=False)
class Collection:
    activities: tuple[CalendarOnlyActivity, ...]
    complete: bool = True
    present_identities: tuple[str, ...] = ()


def _fetch(source: CalendarOnlySource) -> bytes:
    try:
        request = Request(source.url, headers={'Accept': 'text/calendar',
                                               'User-Agent': 'FamilyActivitySync/1'})
        with urlopen(request, timeout=30) as response:
            final = urlsplit(response.url)
            origin = urlsplit(source.url)
            if (response.status != 200 or final.scheme != 'https'
                    or final.hostname != origin.hostname or final.username
                    or final.password or final.port is not None):
                raise ValueError
            payload = response.read(MAX_FEED_BYTES + 1)
            if len(payload) > MAX_FEED_BYTES:
                raise ValueError
            return payload
    except Exception:
        raise Hold('ICAL_FETCH_INCOMPLETE') from None


def _parse(payload: bytes) -> tuple[dict[str, list[tuple[dict[str, str], str]]], ...]:
    """Reuse production's unfolded-line and complete VCALENDAR pattern."""
    try:
        if type(payload) is not bytes or len(payload) > MAX_FEED_BYTES:
            raise ValueError
        lines = []
        for line in payload.decode('utf-8-sig').splitlines():
            if line.startswith((' ', '\t')):
                if not lines:
                    raise ValueError
                lines[-1] += line[1:]
            else:
                lines.append(line)
        if not lines or lines[0] != 'BEGIN:VCALENDAR' or lines[-1] != 'END:VCALENDAR':
            raise ValueError
        stack, events, current = [], [], None
        version = prodid = 0
        method = None
        for line in lines:
            if line.startswith('BEGIN:'):
                component = line[6:]
                if component == 'VEVENT' and stack != ['VCALENDAR']:
                    raise ValueError
                stack.append(component)
                if component == 'VEVENT':
                    current = {}
            elif line.startswith('END:'):
                component = line[4:]
                if not stack or stack[-1] != component:
                    raise ValueError
                if component == 'VEVENT':
                    events.append(current)
                    current = None
                stack.pop()
            elif stack == ['VCALENDAR', 'VEVENT']:
                if ':' not in line:
                    raise ValueError
                key, raw = line.split(':', 1)
                parts = key.split(';')
                params = {}
                for part in parts[1:]:
                    name, sep, value = part.partition('=')
                    if not sep or not name or name.upper() in params:
                        raise ValueError
                    params[name.upper()] = value.strip('"')
                current.setdefault(parts[0].upper(), []).append((params, raw))
            elif stack == ['VCALENDAR']:
                if line == 'VERSION:2.0':
                    version += 1
                elif line.startswith('PRODID:') and line[7:].strip():
                    prodid += 1
                elif line.startswith('METHOD:'):
                    if method is not None or line[7:] not in ('PUBLISH', 'CANCEL'):
                        raise ValueError
                    method = line[7:]
                elif ':' not in line:
                    raise ValueError
        if stack or version != 1 or prodid != 1 or len(events) > MAX_EVENTS:
            raise ValueError
        if method == 'CANCEL':
            for event in events:
                if 'STATUS' in event and (len(event['STATUS']) != 1 or event['STATUS'][0][1] != 'CANCELLED'):
                    raise ValueError
                event.setdefault('STATUS', [({}, 'CANCELLED')])
        return tuple(events)
    except (UnicodeError, ValueError, TypeError, AttributeError):
        raise Hold('ICAL_CALENDAR_INVALID') from None


def _one(event, name: str, *, optional: bool = False):
    values = event.get(name, [])
    if not values and optional:
        return None
    if optional and len(values) == 1 and not values[0][1].strip():
        return None
    if len(values) != 1 or not values[0][1].strip():
        raise Hold('ICAL_EVENT_INCOMPLETE')
    return values[0]


def _unescape(value: str) -> str:
    result, index = [], 0
    while index < len(value):
        if value[index] != '\\':
            result.append(value[index]); index += 1; continue
        if index + 1 >= len(value) or value[index + 1] not in 'nN,;\\':
            raise Hold('ICAL_TEXT_INVALID')
        following = value[index + 1]
        result.append('\n' if following in 'nN' else following)
        index += 2
    return ''.join(result)


def _localize(wall: datetime, zone: ZoneInfo) -> datetime:
    choices = {wall.replace(tzinfo=zone, fold=fold).astimezone(UTC)
               for fold in (0, 1)
               if wall.replace(tzinfo=zone, fold=fold).astimezone(UTC)
               .astimezone(zone).replace(tzinfo=None) == wall}
    if len(choices) != 1:
        raise Hold('ICAL_TIME_UNVERIFIED')
    return next(iter(choices)).astimezone(zone)


def _stamp(property_, default_zone: ZoneInfo) -> tuple[datetime, bool]:
    params, raw = property_
    try:
        if params == {'VALUE': 'DATE'}:
            day = datetime.strptime(raw, '%Y%m%d').date()
            return _localize(datetime.combine(day, time()), default_zone), True
        if raw.endswith('Z') and not params:
            return datetime.strptime(raw, '%Y%m%dT%H%M%SZ').replace(tzinfo=UTC), False
        if set(params) not in (set(), {'TZID'}):
            raise ValueError
        zone = ZoneInfo(params['TZID']) if 'TZID' in params else default_zone
        return _localize(datetime.strptime(raw, '%Y%m%dT%H%M%S'), zone), False
    except (ValueError, KeyError, OverflowError):
        raise Hold('ICAL_TIME_UNVERIFIED') from None


def _occurrence_id(stamp: datetime, all_day: bool, zone: ZoneInfo) -> str:
    return (stamp.astimezone(zone).date().isoformat() if all_day else
            stamp.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ'))


def _window(now: datetime, zone: ZoneInfo) -> tuple[datetime, datetime]:
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise Hold('ICAL_CLOCK_UNVERIFIED')
    day = now.astimezone(zone).date()
    month_index = day.year * 12 + day.month - 1 + 2
    year, zero_month = divmod(month_index, 12)
    end_day = min(day.day, monthrange(year, zero_month + 1)[1])
    return (_localize(datetime.combine(day, time()), zone),
            _localize(datetime(year, zero_month + 1, end_day), zone))


def _rule(event) -> dict[str, str] | None:
    item = _one(event, 'RRULE', optional=True)
    if item is None:
        return None
    params, raw = item
    if params:
        raise Hold('ICAL_RECURRENCE_UNSUPPORTED')
    rule = {}
    for part in raw.split(';'):
        key, sep, value = part.partition('=')
        key = key.upper()
        if not sep or key in rule or not value:
            raise Hold('ICAL_RECURRENCE_UNSUPPORTED')
        rule[key] = value
    if (set(rule) - {'FREQ', 'INTERVAL', 'COUNT', 'UNTIL', 'BYDAY', 'BYMONTHDAY'}
            or rule.get('FREQ') not in {'DAILY', 'WEEKLY', 'MONTHLY', 'YEARLY'}
            or 'COUNT' in rule and 'UNTIL' in rule):
        raise Hold('ICAL_RECURRENCE_UNSUPPORTED')
    return rule


def _schedule(start: datetime, all_day: bool, rule: dict[str, str] | None,
              window_end: datetime, zone: ZoneInfo):
    if rule is None:
        return [(None, start)]
    try:
        interval = int(rule.get('INTERVAL', '1'))
        count = int(rule['COUNT']) if 'COUNT' in rule else None
        if not 1 <= interval <= 366 or count is not None and not 1 <= count <= MAX_OCCURRENCES:
            raise ValueError
        until_date = date.fromisoformat(f"{rule['UNTIL'][:4]}-{rule['UNTIL'][4:6]}-{rule['UNTIL'][6:8]}") if (
            'UNTIL' in rule and len(rule['UNTIL']) == 8) else None
        until = (_stamp(({}, rule['UNTIL']), zone)[0]
                 if 'UNTIL' in rule and until_date is None else None)
        byday = rule.get('BYDAY')
        weekdays = set(byday.split(',')) if byday else {tuple(WEEKDAYS)[start.weekday()]}
        if byday and (rule['FREQ'] != 'WEEKLY' or not weekdays <= set(WEEKDAYS)
                      or tuple(WEEKDAYS)[start.weekday()] not in weekdays):
            raise ValueError
        monthday = int(rule['BYMONTHDAY']) if 'BYMONTHDAY' in rule else start.day
        if 'BYMONTHDAY' in rule and (rule['FREQ'] != 'MONTHLY' or monthday != start.day):
            raise ValueError
        if rule['FREQ'] != 'WEEKLY' and byday or not 1 <= monthday <= 31:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise Hold('ICAL_RECURRENCE_UNSUPPORTED') from None
    if (window_end.date() - start.date()).days > MAX_SCAN_DAYS:
        raise Hold('ICAL_RECURRENCE_UNSUPPORTED')
    selected, generated = [], 0
    day = start.date()
    local_end_day = window_end.astimezone(zone).date() + timedelta(days=1)
    while day < local_end_day and (day - start.date()).days <= MAX_SCAN_DAYS:
        delta = (day - start.date()).days
        freq = rule['FREQ']
        if freq == 'DAILY':
            chosen = delta % interval == 0
        elif freq == 'WEEKLY':
            week = (delta + start.weekday()) // 7
            chosen = week % interval == 0 and tuple(WEEKDAYS)[day.weekday()] in weekdays
        elif freq == 'MONTHLY':
            months = (day.year - start.year) * 12 + day.month - start.month
            chosen = months % interval == 0 and day.day == monthday
        else:
            chosen = (day.year - start.year) % interval == 0 and (day.month, day.day) == (start.month, start.day)
        if chosen:
            stamp = _localize(datetime.combine(day, start.astimezone(zone).timetz().replace(tzinfo=None)), zone)
            if (until_date is not None and stamp.astimezone(zone).date() > until_date
                    or until is not None and stamp > until
                    or count is not None and generated >= count):
                break
            generated += 1
            if generated > MAX_OCCURRENCES:
                raise Hold('ICAL_RECURRENCE_UNSUPPORTED')
            selected.append((_occurrence_id(stamp, all_day, zone), stamp))
        day += timedelta(days=1)
    return selected


def _children(source: CalendarOnlySource, event) -> tuple[str, ...]:
    mapping = dict(source.category_children)
    if not mapping:
        return source.child_ids
    categories = []
    for params, raw in event.get('CATEGORIES', []):
        if params:
            raise Hold('ICAL_CHILD_UNVERIFIED')
        categories.extend(_unescape(part).strip().casefold()
                          for part in re.split(r'(?<!\\),', raw))
    if not categories:
        raise Hold('ICAL_CHILD_UNVERIFIED')
    selected = {child for category in categories for child in mapping.get(category, ())}
    return tuple(sorted(selected))


def read_source(config: Config, source_id: str, *, now: datetime,
                fetcher=None) -> Collection:
    """Read one complete source; fetcher is injectable for networkless tests."""
    sources = [row for row in config.calendar_only_sources if row.source_id == source_id]
    if len(sources) != 1 or not sources[0].url:
        raise Hold('ICAL_SOURCE_UNCONFIGURED')
    source = sources[0]
    try:
        payload = (fetcher or _fetch)(source)
    except Hold:
        raise
    except Exception:
        raise Hold('ICAL_FETCH_INCOMPLETE') from None
    events = _parse(payload)
    zone = ZoneInfo(config.timezone)
    window_start, window_end = _window(now, zone)
    grouped = {}
    for event in events:
        uid = _unescape(_one(event, 'UID')[1])
        if not uid or len(uid) > 250 or any(ord(char) < 33 for char in uid):
            raise Hold('ICAL_IDENTITY_UNVERIFIED')
        grouped.setdefault(uid, []).append(event)
    result = {}
    present = set()
    for uid, group in grouped.items():
        masters = [event for event in group if 'RECURRENCE-ID' not in event]
        if len(masters) != 1:
            raise Hold('ICAL_IDENTITY_UNVERIFIED')
        master = masters[0]
        if any(name in master for name in ('RDATE', 'DURATION')):
            raise Hold('ICAL_RECURRENCE_UNSUPPORTED')
        start, all_day = _stamp(_one(master, 'DTSTART'), zone)
        event_zone = start.tzinfo
        end, end_all_day = _stamp(_one(master, 'DTEND'), zone)
        if all_day != end_all_day or end < start:
            raise Hold('ICAL_TIME_UNVERIFIED')
        duration = end - start
        title = _unescape(_one(master, 'SUMMARY')[1])
        description_property = _one(master, 'DESCRIPTION', optional=True)
        location_property = _one(master, 'LOCATION', optional=True)
        description = _unescape(description_property[1]) if description_property else ''
        location = _unescape(location_property[1]) if location_property else None
        status = _one(master, 'STATUS', optional=True)
        state = status[1] if status else 'CONFIRMED'
        if state not in ('CONFIRMED', 'CANCELLED'):
            raise Hold('ICAL_STATUS_UNVERIFIED')
        children = _children(source, master)
        rule = _rule(master)
        if any(name in master for name in ('EXRULE',)):
            raise Hold('ICAL_RECURRENCE_UNSUPPORTED')
        if rule is None and 'EXDATE' in master:
            raise Hold('ICAL_RECURRENCE_UNSUPPORTED')
        exclusions = set()
        for params, raw in master.get('EXDATE', []):
            for value in raw.split(','):
                excluded, date_only = _stamp((params, value), zone)
                if date_only != all_day:
                    raise Hold('ICAL_RECURRENCE_UNSUPPORTED')
                exclusions.add(_occurrence_id(excluded, all_day, event_zone))
        occurrences = {key: stamp for key, stamp in _schedule(start, all_day, rule, window_end, event_zone)
                       if key not in exclusions}
        overrides = {}
        for event in group:
            if event is master:
                continue
            if any(name in event for name in ('RRULE', 'RDATE', 'EXRULE', 'EXDATE', 'DURATION')):
                raise Hold('ICAL_RECURRENCE_UNSUPPORTED')
            recurrence, recurrence_day = _stamp(_one(event, 'RECURRENCE-ID'), zone)
            if recurrence_day != all_day or rule is None:
                raise Hold('ICAL_RECURRENCE_UNSUPPORTED')
            key = _occurrence_id(recurrence, all_day, event_zone)
            if key not in occurrences or key in overrides:
                raise Hold('ICAL_IDENTITY_UNVERIFIED')
            overrides[key] = event
        for key, scheduled in occurrences.items():
            event = overrides.get(key)
            actual_start, actual_end = scheduled, scheduled + duration
            event_title, event_description, event_location, event_children = title, description, location, children
            event_state = state
            if event is not None:
                if 'DTSTART' in event:
                    actual_start, override_all_day = _stamp(_one(event, 'DTSTART'), zone)
                    if override_all_day != all_day:
                        raise Hold('ICAL_TIME_UNVERIFIED')
                    actual_end = actual_start + duration
                if 'DTEND' in event:
                    actual_end, override_all_day = _stamp(_one(event, 'DTEND'), zone)
                    if override_all_day != all_day:
                        raise Hold('ICAL_TIME_UNVERIFIED')
                if 'SUMMARY' in event:
                    event_title = _unescape(_one(event, 'SUMMARY')[1])
                if 'DESCRIPTION' in event:
                    description_property = _one(event, 'DESCRIPTION', optional=True)
                    event_description = _unescape(description_property[1]) if description_property else ''
                if 'LOCATION' in event:
                    location_property = _one(event, 'LOCATION', optional=True)
                    event_location = _unescape(location_property[1]) if location_property else None
                if 'CATEGORIES' in event:
                    event_children = _children(source, event)
                if 'STATUS' in event:
                    event_state = _one(event, 'STATUS')[1]
                if event_state not in ('CONFIRMED', 'CANCELLED'):
                    raise Hold('ICAL_STATUS_UNVERIFIED')
            if actual_end < actual_start:
                raise Hold('ICAL_TIME_UNVERIFIED')
            identity = calendar_only_identity(source_id, uid, key)
            if not event_children or actual_end == actual_start:
                present.add(identity)
                continue
            activity = calendar_only_activity(config, source_id, uid=uid,
                occurrence_id=key, child_ids=event_children, original_title=event_title,
                start=actual_start, end=actual_end, location=event_location,
                status=event_state.lower(), original_description=event_description)
            present.add(activity.identity)
            if not window_start <= actual_start < window_end:
                continue
            if activity.identity in result:
                if result[activity.identity] != activity:
                    raise Hold('ICAL_IDENTITY_UNVERIFIED')
            else:
                result[activity.identity] = activity
                if len(result) > MAX_ACTIVITIES:
                    raise Hold('ICAL_SOURCE_TOO_LARGE')
    return Collection(tuple(sorted(result.values(), key=lambda item: (item.start, item.identity))),
                      present_identities=tuple(sorted(present)))
