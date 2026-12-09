"""Staged Family Calendar subset adapted from A03 family_planner/family_writer.

Only an injected transport can write. No OAuth, Google client or HTTP transport
is constructed here. Source and destination reads must be complete before plan.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from children_identity import ActivityCandidate, ReasonCode, strong_identity_reasons
from family_rsvp import Hold, Journal as RsvpJournal, Invitation, _write


MARKER = "FamilyActivitySync:managed-copy"
FAMILY_WORDS = {
    'en': {
        'calendar_activity': 'Calendar activity', 'training': 'Training', 'match': 'Match',
        'calendar_base': 'Calendar activity. No RSVP is requested.',
        'training_base': 'Training from a subscribed calendar.',
        'match_base': 'Match from a subscribed calendar.',
        'meeting_time': 'Meeting time', 'activity_start': 'Activity start time',
        'changing_room': 'Meeting instructions: Changing room.',
        'bring_partial': 'Bring (partial)', 'equipment': 'Equipment mentioned',
        'source_link': 'Source link',
        'review': 'Additional source details need review.',
    },
    'sv': {
        'calendar_activity': 'Kalenderaktivitet', 'training': 'Träning', 'match': 'Match',
        'calendar_base': 'Kalenderaktivitet. Ingen OSA efterfrågas.',
        'training_base': 'Träning från en prenumererad kalender.',
        'match_base': 'Match från en prenumererad kalender.',
        'meeting_time': 'Samlingstid', 'activity_start': 'Aktivitetsstart',
        'changing_room': 'Samlingsplats: Omklädningsrum.',
        'bring_partial': 'Ta med (delvis)', 'equipment': 'Utrustning nämns',
        'source_link': 'Källänk',
        'review': 'Ytterligare källinformation behöver granskas.',
    },
}


@dataclass(frozen=True, repr=False)
class SourceRule:
    calendar_id: str
    child_id: str
    provider: str
    training_prefixes: tuple[str, ...]
    match_prefixes: tuple[str, ...]
    team_id: str | None = None
    team: str | None = None
    group: str | None = None


@dataclass(frozen=True, repr=False)
class CalendarOnlySource:
    source_id: str
    child_ids: tuple[str, ...]
    source_type: str = "calendar_only"
    url: str | None = None
    category_children: tuple[tuple[str, tuple[str, ...]], ...] = ()


@dataclass(frozen=True, repr=False)
class Config:
    family_calendar_id: str
    timezone: str
    invitees: tuple[str, ...]
    sources: tuple[SourceRule, ...]
    calendar_only_sources: tuple[CalendarOnlySource, ...] = ()
    approved_texts: tuple[tuple[str, str, str, str], ...] = ()
    communication_language: str = 'en'


def with_approved_texts(config: Config, path: Path) -> Config:
    """Load optional, exact source-line approvals from a private file."""
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return config
    try:
        if (path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077
                or path.parent.is_symlink() or path.parent.stat().st_mode & 0o077):
            raise ValueError
        data = json.loads(path.read_text())
        if (not isinstance(data, dict) or set(data) != {'schema', 'entries'}
                or data['schema'] != 1 or not isinstance(data['entries'], list)
                or len(data['entries']) > 100):
            raise ValueError
        entries = []
        for item in data['entries']:
            if not isinstance(item, dict) or set(item) != {
                    'source_identity', 'description_sha256', 'line_sha256', 'english'}:
                raise ValueError
            identity, description_hash, line_hash, english = (
                item['source_identity'], item['description_sha256'],
                item['line_sha256'], item['english'])
            if (not isinstance(identity, str) or not identity
                    or not all(isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value)
                               for value in (description_hash, line_hash))
                    or not isinstance(english, str) or not english.strip()
                    or len(english) > 1000 or any(ord(char) < 32 for char in english)):
                raise ValueError
            entries.append((identity, description_hash, line_hash, english))
        if len({entry[:3] for entry in entries}) != len(entries):
            raise ValueError
        return replace(config, approved_texts=tuple(entries))
    except (OSError, ValueError, TypeError, KeyError):
        raise Hold('FAMILY_APPROVED_TEXT_INVALID') from None


def load_config(path: Path) -> Config:
    """Accept only a private config; examples are copied to private demo volume."""
    path = Path(path)
    try:
        if (path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077
                or path.parent.is_symlink() or path.parent.stat().st_mode & 0o077):
            raise ValueError
        value = json.loads(path.read_text())
        required = {
                "schema", "family_calendar_id", "timezone", "invitees", "sources"
        }
        if (not isinstance(value, dict) or set(value) not in (required, required | {"calendar_only_sources"})
                or value["schema"] != 1):
            raise ValueError
        calendar_id = value["family_calendar_id"]
        if not isinstance(calendar_id, str) or not calendar_id.strip() or calendar_id == "primary":
            raise ValueError
        zone = value["timezone"]
        if not isinstance(zone, str):
            raise ValueError
        ZoneInfo(zone)
        invitees = value["invitees"]
        if (not isinstance(invitees, list) or not 1 <= len(invitees) <= 4
                or any(not isinstance(v, str) or not re.fullmatch(r"[^@\s]+@[^@\s]+", v)
                       for v in invitees) or len({v.casefold() for v in invitees}) != len(invitees)):
            raise ValueError
        sources = value["sources"]
        if not isinstance(sources, list) or not 1 <= len(sources) <= 20:
            raise ValueError
        rules = []
        for item in sources:
            if (not isinstance(item, dict) or set(item) - {"team_id", "team", "group"} != {
                    "calendar_id", "child_id", "provider", "training_prefixes", "match_prefixes"
            } or any(not isinstance(item[k], str) or not item[k].strip()
                     for k in ("calendar_id", "child_id", "provider"))
                    or ("team_id" in item and (not isinstance(item["team_id"], str)
                        or not item["team_id"].strip()))
                    or ("team" in item and (not isinstance(item["team"], str)
                        or not 1 <= len(item["team"].strip()) <= 60))
                    or ("group" in item and (not isinstance(item["group"], str)
                        or not 1 <= len(item["group"].strip()) <= 60))
                    or item["calendar_id"] == calendar_id
                    or item["provider"] not in {"Svenskalag", "SportAdmin", "iCal"}):
                raise ValueError
            for key in ("training_prefixes", "match_prefixes"):
                values = item[key]
                if (not isinstance(values, list) or len(values) > 10 or
                        any(not isinstance(v, str) or not 1 <= len(v.strip()) <= 80
                            for v in values)):
                    raise ValueError
            if not item["training_prefixes"] and not item["match_prefixes"]:
                raise ValueError
            rules.append(SourceRule(item["calendar_id"], item["child_id"],
                                    item["provider"], tuple(item["training_prefixes"]),
                                    tuple(item["match_prefixes"]), item.get("team_id"),
                                    item.get("team"), item.get("group")))
        if len({(r.calendar_id, r.child_id) for r in rules}) != len(rules):
            raise ValueError
        direct = value.get("calendar_only_sources", [])
        if not isinstance(direct, list) or len(direct) > 20:
            raise ValueError
        calendar_only = []
        for item in direct:
            if (not isinstance(item, dict) or set(item) not in (
                    {"id", "type", "children"},
                    {"id", "type", "children", "url"},
                    {"id", "type", "children", "url", "category_children"})
                    or item["type"] != "calendar_only"
                    or not isinstance(item["id"], str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", item["id"])
                    or item["id"] == calendar_id
                    or item["id"] in {r.calendar_id for r in rules}
                    or not isinstance(item["children"], list)
                    or not 1 <= len(item["children"]) <= 20
                    or any(not isinstance(child, str) or not re.fullmatch(
                        r"[A-Za-z0-9_-]{1,60}", child) for child in item["children"])
                    or len(set(item["children"])) != len(item["children"])):
                raise ValueError
            url = item.get("url")
            if url is not None:
                from urllib.parse import urlsplit
                if not isinstance(url, str) or len(url) > 1000:
                    raise ValueError
                parts = urlsplit(url)
                if (parts.scheme != "https"
                        or not parts.hostname or parts.username or parts.password
                        or parts.port is not None or parts.fragment):
                    raise ValueError
            mapping = item.get("category_children", {})
            if (not isinstance(mapping, dict) or len(mapping) > 30
                    or any(not isinstance(category, str) or not category.strip()
                           or not isinstance(children, list) or not children
                           or any(not isinstance(child, str) for child in children)
                           or len(set(children)) != len(children)
                           or not set(children) <= set(item["children"])
                           for category, children in mapping.items())
                    or len({category.casefold() for category in mapping}) != len(mapping)):
                raise ValueError
            calendar_only.append(CalendarOnlySource(item["id"], tuple(sorted(item["children"])),
                url=url, category_children=tuple(sorted((category.casefold(), tuple(sorted(children)))
                    for category, children in mapping.items()))))
        if (len({source.source_id for source in calendar_only}) != len(calendar_only)
                or len({source.url for source in calendar_only if source.url}) !=
                   sum(bool(source.url) for source in calendar_only)):
            raise ValueError
        return Config(calendar_id, zone, tuple(invitees), tuple(rules), tuple(calendar_only))
    except (OSError, ValueError, KeyError, TypeError):
        raise Hold("FAMILY_CONFIG_INVALID") from None


@dataclass(frozen=True, repr=False)
class Activity:
    calendar_id: str
    event_id: str
    ical_uid: str
    child_id: str
    activity: str
    kind: str
    start: datetime
    end: datetime
    location: str
    original_description: str = ""

    @property
    def identity(self):
        return f"{self.calendar_id}:{self.event_id}"


@dataclass(frozen=True, repr=False)
class CalendarOnlyActivity:
    source_id: str
    uid: str
    occurrence_id: str | None
    child_ids: tuple[str, ...]
    original_title: str
    start: datetime
    end: datetime
    location: str | None
    status: str
    original_description: str = ""

    @property
    def identity(self) -> str:
        return calendar_only_identity(self.source_id, self.uid, self.occurrence_id)


def calendar_only_identity(source_id: str, uid: str, occurrence_id: str | None) -> str:
    native = json.dumps((uid, occurrence_id), ensure_ascii=False)
    return "calendar_only:" + source_id + ":" + hashlib.sha256(native.encode()).hexdigest()


def calendar_only_activity(config: Config, source_id: str, *, uid: str,
                           occurrence_id: str | None, child_ids: tuple[str, ...],
                           original_title: str, start: datetime, end: datetime,
                           location: str | None, status: str = "confirmed",
                           original_description: str = "") -> CalendarOnlyActivity:
    """Normalize a parsed event independently of the source reader."""
    sources = [source for source in config.calendar_only_sources if source.source_id == source_id]
    if (len(sources) != 1 or not isinstance(uid, str) or not uid.strip()
            or len(uid) > 250 or not isinstance(occurrence_id, (str, type(None)))
            or occurrence_id == "" or isinstance(occurrence_id, str) and len(occurrence_id) > 250
            or type(child_ids) is not tuple or not child_ids
            or any(not isinstance(child, str) for child in child_ids)
            or child_ids != tuple(sorted(set(child_ids)))
            or not set(child_ids) <= set(sources[0].child_ids)
            or not isinstance(original_title, str) or not original_title.strip()
            or len(original_title) > 300 or any(c in original_title for c in "\r\n\x00")
            or not isinstance(start, datetime) or not isinstance(end, datetime)
            or start.tzinfo is None or end.tzinfo is None or end <= start
            or location is not None and (not isinstance(location, str) or any(c in location for c in "\r\n\x00"))
            or not isinstance(original_description, str) or len(original_description) > 10000
            or status not in {"confirmed", "cancelled"}):
        raise Hold("CALENDAR_ONLY_IDENTITY_UNVERIFIED")
    return CalendarOnlyActivity(source_id, uid, occurrence_id, child_ids,
                                original_title, start, end, location, status, original_description)


@dataclass(frozen=True, repr=False)
class UnclassifiedSource:
    """Verified source candidate excluded from the action plan."""
    calendar_id: str
    event_id: str
    ical_uid: str
    child_id: str | None
    reason: str = "TITLE_UNCLASSIFIED"
    original_title: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    source_label: str | None = None
    location: str | None = None


def activity_from_event(config: Config, calendar_id: str, event: dict, *,
                        allow_unclassified: bool = False) -> Activity | UnclassifiedSource:
    """Classify one Google Calendar event from a configured iCal subscription."""
    rules = [rule for rule in config.sources if rule.calendar_id == calendar_id]
    if not rules or not isinstance(event, dict):
        raise Hold("FAMILY_SOURCE_UNCONFIGURED")
    try:
        event_id, uid = event["id"], event["iCalUID"]
        title = event["summary"]
        start = datetime.fromisoformat(event["start"]["dateTime"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(event["end"]["dateTime"].replace("Z", "+00:00"))
        location = event.get("location", "")
        description = event.get("description", "")
        if (event.get("status") != "confirmed" or not all(isinstance(v, str) and v.strip()
                for v in (event_id, uid, title)) or not isinstance(location, str)
                or not isinstance(description, str)
                or start.tzinfo is None or end.tzinfo is None or end <= start):
            raise ValueError
        # A confirmed calendar row can still have a cancelled title. Without
        # an exact owned-copy link it is neither an active event nor a CANCEL.
        if re.search(r"(?<!\w)inställd(?:a|t)?(?!\w)", title, re.IGNORECASE):
            if allow_unclassified and len(rules) == 1:
                return UnclassifiedSource(calendar_id, event_id, uid, rules[0].child_id,
                                          "CANCELLED_TITLE_UNBOUND")
            raise ValueError
        matches = []
        for rule in rules:
            for kind, prefixes in (("TRAINING", rule.training_prefixes),
                                   ("MATCH", rule.match_prefixes)):
                if any((title.casefold() == prefix.casefold() if rule.provider == "SportAdmin"
                        else title.casefold().startswith(prefix.casefold())) for prefix in prefixes):
                    matches.append((rule, kind))
        # The private 022 evidence contains nine Svenskalag training rows whose
        # first compound word ends in "träning". The single calendar binding
        # supplies the child; shared or ambiguous calendars never use this rule.
        if (not matches and len(rules) == 1 and rules[0].provider == "Svenskalag"
                and re.match(r"^[^\W\d_]+träning(?=\W|$)", title, re.IGNORECASE)):
            matches.append((rules[0], "TRAINING"))
        if not matches and allow_unclassified and len(rules) == 1:
            return UnclassifiedSource(calendar_id, event_id, uid, rules[0].child_id,
                "TITLE_UNCLASSIFIED", title, start, end, rules[0].provider, location)
        if not matches and allow_unclassified and len(rules) > 1:
            providers = {rule.provider for rule in rules}
            return UnclassifiedSource(calendar_id, event_id, uid, None,
                "CHILD_TO_CONFIRM", title, start, end,
                next(iter(providers)) if len(providers) == 1 else "Shared calendar",
                location)
        if len(matches) != 1:
            raise ValueError
        rule, kind = matches[0]
        return Activity(calendar_id, event_id, uid, rule.child_id, title,
                        kind, start, end, location, description)
    except (KeyError, ValueError, TypeError, AttributeError):
        raise Hold("FAMILY_ACTIVITY_UNVERIFIED") from None


@dataclass(frozen=True)
class Action:
    operation: str
    source_identity: str
    event_id: str | None
    reason: str


def load_production_owned(path: Path, config: Config) -> dict[str, dict]:
    """Load explicit private coverage evidence; it never grants write ownership."""
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return {}
    try:
        if (path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077
                or path.parent.is_symlink() or path.parent.stat().st_mode & 0o077):
            raise ValueError
        raw = json.loads(path.read_text(encoding="utf-8"))
        if (type(raw) is not dict or set(raw) != {"schema", "family_calendar_id", "bindings"}
                or raw["schema"] != 1 or raw["family_calendar_id"] != config.family_calendar_id
                or type(raw["bindings"]) is not list or len(raw["bindings"]) > 20):
            raise ValueError
        bindings = {}
        copy_ids, uids = set(), set()
        fields = {"source_identity", "source_uid", "child_id", "activity",
                  "start", "end", "location", "copy_id", "production_create_sha256"}
        for row in raw["bindings"]:
            if (type(row) is not dict or set(row) != fields
                    or any(type(row[key]) is not str or not row[key]
                           for key in fields - {"location"})
                    or type(row["location"]) is not str
                    or not re.fullmatch(r"[0-9a-f]{64}", row["production_create_sha256"])
                    or row["source_identity"] in bindings or row["copy_id"] in copy_ids
                    or row["source_uid"] in uids):
                raise ValueError
            bindings[row["source_identity"]] = row
            copy_ids.add(row["copy_id"])
            uids.add(row["source_uid"])
        return bindings
    except (OSError, ValueError, KeyError, TypeError):
        raise Hold("PRODUCTION_BINDINGS_INVALID") from None


def _production_owned_action(config: Config, source: Activity, copies: tuple[dict, ...],
                             binding: dict) -> Action:
    if (source.ical_uid != binding["source_uid"] or source.child_id != binding["child_id"]):
        return Action("HOLD", source.identity, None, "PRODUCTION_BINDING_CONFLICT")
    found = [copy for copy in copies if copy["id"] == binding["copy_id"]]
    if len(found) != 1:
        return Action("HOLD", source.identity, None, "PRODUCTION_COPY_UNVERIFIED")
    copy = found[0]
    description = copy.get("description", "")
    alias = "Source identity: " + source.identity
    if (copy.get("calendar_id") != config.family_calendar_id
            or copy.get("status") != "confirmed"
            or not isinstance(description, str)
            or "ChildrenActivitiesAutomation: managed-copy" not in description.splitlines()
            or alias not in description.splitlines()
            or _source_id(copy)[0] is not None
            or source.child_id.casefold() not in str(copy.get("summary", "")).casefold()):
        return Action("HOLD", source.identity, None, "PRODUCTION_COPY_UNVERIFIED")
    if (source.activity != binding["activity"] or source.start.isoformat() != binding["start"]
            or source.end.isoformat() != binding["end"] or source.location != binding["location"]):
        return Action("HOLD", source.identity, None, "PRODUCTION_SOURCE_CHANGED")
    try:
        copy_start = datetime.fromisoformat(copy["start"]["dateTime"].replace("Z", "+00:00"))
        copy_end = datetime.fromisoformat(copy["end"]["dateTime"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError, AttributeError):
        return Action("HOLD", source.identity, None, "PRODUCTION_COPY_UNVERIFIED")
    if (copy_start != source.start or copy_end != source.end
            or copy.get("location", "") != binding["location"]):
        return Action("HOLD", source.identity, None, "PRODUCTION_COPY_UNVERIFIED")
    return Action("HOLD", source.identity, copy["id"], "EXISTING_PRODUCTION_OWNED")


def _source_id(copy: dict) -> tuple[str | None, str | None, str | None]:
    properties = copy.get("extendedProperties")
    private = properties.get("private") if isinstance(properties, dict) else None
    if not isinstance(private, dict) or private.get("marker") != MARKER:
        return None, None, None
    return private.get("source_identity"), private.get("source_uid"), private.get("child_id")


def _matches(source: Activity | CalendarOnlyActivity, copy: dict) -> bool:
    if isinstance(source, CalendarOnlyActivity):
        properties = copy.get("extendedProperties")
        private = properties.get("private") if isinstance(properties, dict) else None
        return (isinstance(private, dict) and private.get("marker") == MARKER
                and private.get("source_type") == "calendar_only"
                and private.get("source_identity") == source.identity
                and private.get("source_uid") == source.uid
                and private.get("occurrence_id") == (source.occurrence_id or "")
                and isinstance(private.get("child_ids"), list)
                and bool(private["child_ids"]))
    prior_id, uid, child = _source_id(copy)
    if child != source.child_id:
        return False
    if not isinstance(prior_id, str) or ":" not in prior_id:
        return False
    cal, event = prior_id.rsplit(":", 1)
    reasons = strong_identity_reasons(
        ActivityCandidate("new", "google_calendar", source.event_id,
                          source.calendar_id, source.ical_uid),
        ActivityCandidate("prior", "google_calendar", event, cal, uid))
    return (prior_id == source.identity and uid == source.ical_uid
            and ReasonCode.SAME_NATIVE_SOURCE_ID in reasons)


def _meeting_time(original: str, start: datetime, zone: ZoneInfo) -> tuple[int, str, str] | None:
    """Accept one explicit meeting clock no later than local activity start."""
    meeting_lines = [(index, line) for index, line in enumerate(original.splitlines())
                     if re.search(r'\bSamling\b', line, re.IGNORECASE)]
    if len(meeting_lines) != 1:
        return None
    index, line = meeting_lines[0]
    match = re.fullmatch(
        r'\s*Samling:\s*([^0-9\r\n]*?)\bkl\.?\s+([01]?\d|2[0-3]):([0-5]\d)\s*',
        line, re.IGNORECASE)
    if match is None:
        return None
    if re.search(r'\b(imorgon|morgon|idag|igår|före|efter|nästa|innan|'
                 r'måndag|tisdag|onsdag|torsdag|fredag|lördag|söndag)\b',
                 match[1], re.IGNORECASE):
        return None
    hour, minute = int(match[2]), int(match[3])
    local_start = start.astimezone(zone)
    if hour * 60 + minute > local_start.hour * 60 + local_start.minute:
        return None
    return index, f'{hour:02d}:{minute:02d}', match[1].strip(' ,')


def _practical_notes(original: str, approved_hashes: frozenset[str] = frozenset(),
                     language: str = 'en') -> tuple[str, ...]:
    """Render only explicit equipment nouns; other source context stays under review."""
    notes = []
    equipment = (
        (r'\bkläder efter väder\b', 'weather-appropriate clothing', 'kläder efter väder'),
        (r'\bvarma kläder\b', 'warm clothing', 'varma kläder'),
        (r'\bbenskydd\b', 'shin guards', 'benskydd'),
        (r'\bfotbollsskor\b', 'football shoes', 'fotbollsskor'),
        (r'\bskor\b', 'shoes', 'skor'),
        (r'\bvattenflaska\b', 'water bottle', 'vattenflaska'),
    )
    for line in original.splitlines():
        if hashlib.sha256(line.strip().encode()).hexdigest() in approved_hashes:
            continue
        if '://' in line or (re.search(r'\b(inte|ej|utan)\b', line, re.IGNORECASE)
                             and not re.match(r'^\s*Glöm inte\b', line, re.IGNORECASE)):
            continue
        items = [english if language == 'en' else swedish
                 for pattern, english, swedish in equipment
                 if re.search(pattern, line, re.IGNORECASE)]
        if not any(item in ('weather-appropriate clothing', 'warm clothing',
                            'kläder efter väder', 'varma kläder') for item in items) and re.search(
                r'\bkläder\b', line, re.IGNORECASE):
            items.insert(0, 'clothing' if language == 'en' else 'kläder')
        if not items:
            continue
        directive = (re.match(r'^\s*(Ta med|Medtag)\b', line, re.IGNORECASE)
                     and not re.search(r'\b(om|eller)\b', line, re.IGNORECASE))
        label = FAMILY_WORDS[language]['bring_partial' if directive else 'equipment']
        notes.append(f'{label}: {", ".join(items)}')
    return tuple(notes)


def _family_description(base: str, original: str, start: datetime, zone: ZoneInfo,
                        approvals: tuple[tuple[str, str], ...] = (),
                        language: str = 'en') -> str:
    """Show narrowly verified source facts in the configured language."""
    if not original.strip():
        return base
    words = FAMILY_WORDS[language]
    lines = [base]
    too_long = len(original) > 10000
    review = too_long
    approved = dict(approvals)
    approved_hashes = frozenset(approved)
    meeting = _meeting_time(original, start, zone) if not too_long else None
    if meeting is not None:
        meeting_line = original.splitlines()[meeting[0]].strip()
        meeting_hash = hashlib.sha256(meeting_line.encode()).hexdigest()
        if meeting_hash in approved:
            lines.append(approved[meeting_hash])
        else:
            lines.append(f'{words["meeting_time"]}: {meeting[1]}')
        lines.append(f'{words["activity_start"]}: {start.astimezone(zone):%H:%M}')
        if meeting_hash not in approved and meeting[2].casefold() == 'omklädningsrum':
            lines.append(words['changing_room'])
        elif meeting_hash not in approved and meeting[2]:
            review = True
    if not too_long:
        lines.extend(_practical_notes(original, approved_hashes, language))
    links = 0
    for index, raw in enumerate(original.splitlines() if not too_long else ()):
        if meeting is not None and index == meeting[0]:
            continue
        line = raw.strip()
        if not line:
            continue
        line_hash = hashlib.sha256(line.encode()).hexdigest()
        if line_hash in approved:
            lines.append(approved[line_hash])
            continue
        if language == 'en' and line.startswith('English: '):
            note = line.removeprefix('English: ').strip()
            if (note and len(note) <= 500 and '://' not in note and '<' not in note
                    and '>' not in note and all(ord(char) >= 32 for char in note)):
                lines.append(note)
                continue
        candidate = line
        for prefix in ('Details: ', 'More info: '):
            if candidate.startswith(prefix):
                candidate = candidate.removeprefix(prefix).strip()
                break
        try:
            url = urlsplit(candidate)
            valid_url = (candidate.startswith('https://') and len(candidate) <= 500
                         and url.scheme == 'https' and bool(url.hostname)
                         and url.username is None and url.password is None
                         and url.query == '' and url.fragment == ''
                         and not any(char in candidate for char in '<>"\'')
                         and not any(char.isspace() or ord(char) < 33 for char in candidate))
        except ValueError:
            valid_url = False
        if valid_url and links < 3:
            lines.append(words['source_link'] + ': ' + candidate)
            links += 1
        else:
            review = True
    if review:
        lines.append(words['review'])
    return '\n'.join(lines)


def _projection(config: Config, source: Activity | CalendarOnlyActivity) -> dict:
    zone = ZoneInfo(config.timezone)
    language = config.communication_language
    words = FAMILY_WORDS[language]
    description_hash = hashlib.sha256(source.original_description.encode()).hexdigest()
    approvals = tuple((line_hash, english)
        for identity, source_hash, line_hash, english in config.approved_texts
        if language == 'en' and identity == source.identity and source_hash == description_hash)
    if isinstance(source, CalendarOnlyActivity):
        return {
            "summary": f"{' & '.join(source.child_ids)} – {words['calendar_activity']}",
            "start": {"dateTime": source.start.astimezone(zone).isoformat(), "timeZone": config.timezone},
            "end": {"dateTime": source.end.astimezone(zone).isoformat(), "timeZone": config.timezone},
            "location": source.location or "",
            "description": _family_description(
                words['calendar_base'], source.original_description,
                source.start, zone, approvals, language),
            "attendees": [{"email": address} for address in config.invitees],
            "extendedProperties": {"private": {"marker": MARKER,
                "source_type": "calendar_only", "source_identity": source.identity,
                "source_uid": source.uid, "occurrence_id": source.occurrence_id or "",
                "child_ids": list(source.child_ids),
                "original_title": source.original_title}},
        }
    kind = words['training'] if source.kind == "TRAINING" else words['match']
    return {
        "summary": f"{source.child_id} – {kind}",
        "start": {"dateTime": source.start.astimezone(zone).isoformat(), "timeZone": config.timezone},
        "end": {"dateTime": source.end.astimezone(zone).isoformat(), "timeZone": config.timezone},
        "location": source.location,
        "description": _family_description(
            words['training_base' if source.kind == 'TRAINING' else 'match_base'],
            source.original_description, source.start, zone, approvals, language),
        "attendees": [{"email": address} for address in config.invitees],
        "extendedProperties": {"private": {"marker": MARKER,
            "source_identity": source.identity, "source_uid": source.ical_uid,
            "child_id": source.child_id}},
    }


def _projection_matches(copy: dict, desired: dict) -> bool:
    return all(copy.get(key) == value for key, value in desired.items()) and copy.get("status") == "confirmed"


def _prior_language_projection_matches(config: Config,
                                       source: Activity | CalendarOnlyActivity,
                                       copy: dict) -> bool:
    """Changing the family language alone must not rewrite an owned copy."""
    previous = 'sv' if config.communication_language == 'en' else 'en'
    return _projection_matches(copy, _projection(
        replace(config, communication_language=previous), source))


def plan(config: Config, sources: tuple[Activity | CalendarOnlyActivity, ...], copies: tuple[dict, ...], *,
         source_complete: bool, destination_complete: bool,
         no_bindings: dict[str, Invitation] | None = None,
         rsvp_journal: RsvpJournal | None = None,
         family_journal: "FamilyJournal | None" = None,
         production_owned: dict[str, dict] | None = None) -> tuple[Action, ...]:
    """Pure A03-style exact-identity plan; incomplete reads yield HOLD only."""
    if not source_complete or not destination_complete:
        return tuple(Action("HOLD", s.identity, None, "INCOMPLETE_READ") for s in sources)
    if len({s.identity for s in sources}) != len(sources):
        return tuple(Action("HOLD", s.identity, None, "SOURCE_DUPLICATE") for s in sources)
    if any(not isinstance(c, dict) or not isinstance(c.get("id"), str)
           for c in copies) or len({c["id"] for c in copies}) != len(copies):
        return tuple(Action("HOLD", s.identity, None, "DESTINATION_UNVERIFIED") for s in sources)
    uid_sources = {}
    for source in sources:
        uid = source.uid if isinstance(source, CalendarOnlyActivity) else source.ical_uid
        uid_sources.setdefault(uid, []).append(source)
    conflicting_uids = {uid for uid, rows in uid_sources.items()
                        if len({('direct', row.source_id) if isinstance(row, CalendarOnlyActivity)
                                else ('google', row.calendar_id) for row in rows}) > 1
                        and any(isinstance(row, CalendarOnlyActivity) for row in rows)}
    actions = []
    for source in sources:
        uid = source.uid if isinstance(source, CalendarOnlyActivity) else source.ical_uid
        if uid in conflicting_uids:
            actions.append(Action("HOLD", source.identity, None, "SOURCE_UID_CONFLICT"))
            continue
        if isinstance(source, CalendarOnlyActivity):
            actions.append(_plan_calendar_only(config, source, copies, family_journal))
            continue
        if source.calendar_id == config.family_calendar_id or not any(
                r.calendar_id == source.calendar_id and r.child_id == source.child_id
                for r in config.sources):
            actions.append(Action("HOLD", source.identity, None, "SOURCE_IDENTITY_UNVERIFIED"))
            continue
        matched = [copy for copy in copies if _matches(source, copy)]
        if any(isinstance(other, Activity) and other.identity != source.identity
               and other.ical_uid == source.ical_uid
               and (other.calendar_id != source.calendar_id or other.start == source.start)
               for other in sources):
            actions.append(Action("HOLD", source.identity, None, "SOURCE_UID_CONFLICT"))
            continue
        if any(isinstance(other, Activity) and other.calendar_id != source.calendar_id
               and other.child_id == source.child_id and other.kind == source.kind
               and other.start == source.start and other.end == source.end
               and other.activity.strip().casefold() == source.activity.strip().casefold()
               and other.location.strip().casefold() == source.location.strip().casefold()
               for other in sources):
            actions.append(Action("HOLD", source.identity, None,
                                  "POSSIBLE_CROSS_SOURCE_DUPLICATE"))
            continue
        if production_owned and any(row["source_uid"] == source.ical_uid
                                    and identity != source.identity
                                    for identity, row in production_owned.items()):
            actions.append(Action("HOLD", source.identity, None, "PRODUCTION_BINDING_CONFLICT"))
            continue
        if production_owned and source.identity in production_owned:
            actions.append(_production_owned_action(config, source, copies,
                                                    production_owned[source.identity]))
            continue
        if any((_source_id(copy)[0] == source.identity or
                _source_id(copy)[1] == source.ical_uid) and copy not in matched
               for copy in copies):
            actions.append(Action("HOLD", source.identity, None, "COPY_IDENTITY_CONFLICT"))
            continue
        desired = _projection(config, source)
        descriptive = [copy for copy in copies if
                       copy.get("summary") in {
                           f"{source.child_id} – {source.activity}", desired["summary"]}
                       and copy.get("start", {}).get("dateTime") ==
                       desired["start"]["dateTime"]
                       and _source_id(copy)[0] is None]
        if len(matched) > 1 or any(c not in matched for c in descriptive):
            actions.append(Action("HOLD", source.identity, None, "DESTINATION_AMBIGUOUS"))
            continue
        if not matched:
            if no_bindings and source.identity in no_bindings:
                actions.append(Action("HOLD", source.identity, None, "NO_WITHOUT_COPY"))
            else:
                actions.append(Action("CREATE", source.identity, None, "NO_MATCH_COMPLETE"))
            continue
        copy = matched[0]
        if (copy.get("calendar_id") != config.family_calendar_id
                or copy.get("status") not in {"confirmed", "cancelled"}):
            actions.append(Action("HOLD", source.identity, copy["id"], "COPY_UNVERIFIED"))
            continue
        if copy["status"] == "cancelled":
            actions.append(Action("HOLD", source.identity, copy["id"], "COPY_CANCELLED_NO_RECREATE"))
            continue
        if family_journal is not None:
            receipt = family_journal.committed_create(source.identity)
            if (receipt is None or receipt.get("event_id") != copy["id"]
                    or receipt.get("readback") != "VERIFIED_COMMITTED"):
                actions.append(Action("HOLD", source.identity, copy["id"],
                                      "COPY_JOURNAL_UNVERIFIED"))
                continue
        if no_bindings and source.identity in no_bindings:
            invitation = no_bindings[source.identity]
            record = rsvp_journal.read(invitation) if rsvp_journal else None
            receipt = family_journal.committed_create(source.identity) if family_journal else None
            if (not isinstance(record, dict) or record.get("phase") != "COMMITTED"
                    or record.get("submission_diagnostic") != "VERIFIED_COMMITTED"
                    or record.get("decision") != "NO" or record.get("child_id") != source.child_id
                    or record.get("activity") != source.activity
                    or record.get("starts_at") != source.start.isoformat()
                    or receipt is None or receipt.get("event_id") != copy["id"]):
                actions.append(Action("HOLD", source.identity, copy["id"], "NO_BINDING_UNVERIFIED"))
            else:
                actions.append(Action("CANCEL", source.identity, copy["id"], "VERIFIED_NO"))
            continue
        if _projection_matches(copy, _projection(config, source)):
            actions.append(Action("REUSE", source.identity, copy["id"], "EXACT_COPY"))
        elif _prior_language_projection_matches(config, source, copy):
            actions.append(Action("REUSE", source.identity, copy["id"], "LANGUAGE_CHANGE_DEFERRED"))
        else:
            actions.append(Action("UPDATE", source.identity, copy["id"], "SOURCE_CHANGED"))
    return tuple(actions)


def _plan_calendar_only(config: Config, source: CalendarOnlyActivity,
                        copies: tuple[dict, ...], family_journal=None) -> Action:
    if (source.status not in {"confirmed", "cancelled"} or
            not any(row.source_id == source.source_id and
               set(source.child_ids) <= set(row.child_ids)
               for row in config.calendar_only_sources)):
        return Action("HOLD", source.identity, None, "SOURCE_IDENTITY_UNVERIFIED")
    matched = [copy for copy in copies if _matches(source, copy)]
    if len(matched) > 1:
        return Action("HOLD", source.identity, None, "DESTINATION_AMBIGUOUS")
    # A repeated UID from another source or a changed child binding is not an
    # invitation to create another copy. Title and time are never identity.
    if any(copy not in matched and isinstance(copy.get("extendedProperties"), dict)
           and isinstance(copy["extendedProperties"].get("private"), dict)
           and copy["extendedProperties"]["private"].get("marker") == MARKER
           and (copy["extendedProperties"]["private"].get("source_identity") == source.identity
                or (copy["extendedProperties"]["private"].get("source_uid") == source.uid
                    and copy["extendedProperties"]["private"].get("occurrence_id") ==
                    (source.occurrence_id or "")))
           for copy in copies):
        return Action("HOLD", source.identity, None, "COPY_IDENTITY_CONFLICT")
    if not matched:
        return Action("HOLD" if source.status == "cancelled" else "CREATE",
                      source.identity, None,
                      "CANCEL_WITHOUT_COPY" if source.status == "cancelled" else "NO_MATCH_COMPLETE")
    copy = matched[0]
    private = copy["extendedProperties"]["private"]
    configured = next(row for row in config.calendar_only_sources
                      if row.source_id == source.source_id)
    prior_children = private["child_ids"]
    if (any(not isinstance(child, str) for child in prior_children)
            or len(set(prior_children)) != len(prior_children)
            or not set(prior_children) <= set(configured.child_ids)
            or (source.status == "cancelled" and prior_children != list(source.child_ids))):
        return Action("HOLD", source.identity, copy.get("id"), "CHILD_BINDING_CONFLICT")
    if copy.get("calendar_id") != config.family_calendar_id or copy.get("status") not in {"confirmed", "cancelled"}:
        return Action("HOLD", source.identity, copy.get("id"), "COPY_UNVERIFIED")
    if copy["status"] == "cancelled":
        return Action("REUSE" if source.status == "cancelled" else "HOLD",
                      source.identity, copy["id"],
                      "ALREADY_CANCELLED" if source.status == "cancelled" else "COPY_CANCELLED_NO_RECREATE")
    if family_journal is not None:
        receipt = family_journal.committed_create(source.identity)
        if (receipt is None or receipt.get("event_id") != copy["id"]
                or receipt.get("readback") != "VERIFIED_COMMITTED"):
            return Action("HOLD", source.identity, copy["id"],
                          "COPY_JOURNAL_UNVERIFIED")
    if source.status == "cancelled":
        return Action("CANCEL", source.identity, copy["id"], "SOURCE_CANCELLED")
    if _projection_matches(copy, _projection(config, source)):
        return Action("REUSE", source.identity, copy["id"], "EXACT_COPY")
    if _prior_language_projection_matches(config, source, copy):
        return Action("REUSE", source.identity, copy["id"], "LANGUAGE_CHANGE_DEFERRED")
    return Action("UPDATE", source.identity, copy["id"], "SOURCE_CHANGED")


class FamilyJournal:
    """Private durable intent. Any prior uncertain action blocks all retries."""
    def __init__(self, root: Path):
        self.root = Path(root)
        if (not self.root.is_dir() or self.root.is_symlink()
                or self.root.stat().st_mode & 0o077):
            raise Hold("FAMILY_PRIVATE_JOURNAL_REQUIRED")

    @contextmanager
    def locked(self):
        path = self.root / ".lock"
        if path.is_symlink():
            raise Hold("FAMILY_JOURNAL_LINK_BLOCKED")
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _path(self, identity: str, operation: str, fingerprint: str) -> Path:
        digest = hashlib.sha256(f"{identity}\0{operation}\0{fingerprint}".encode()).hexdigest()
        return self.root / (digest + ".json")

    def records(self, identity: str) -> tuple[dict, ...]:
        values = []
        for path in self.root.glob("*.json"):
            if path.is_symlink() or path.stat().st_mode & 0o077:
                raise Hold("FAMILY_JOURNAL_UNVERIFIED")
            try:
                value = json.loads(path.read_text())
            except (OSError, ValueError):
                raise Hold("FAMILY_JOURNAL_UNVERIFIED") from None
            if not isinstance(value, dict) or value.get("schema") != 1:
                raise Hold("FAMILY_JOURNAL_UNVERIFIED")
            if value.get("source_identity") == identity:
                values.append(value)
        return tuple(values)

    def committed_create(self, identity: str) -> dict | None:
        matches = [v for v in self.records(identity) if v.get("operation") == "CREATE"
                   and v.get("phase") == "COMMITTED"]
        return matches[0] if len(matches) == 1 else None

    def reserve(self, action: Action, fingerprint: str, event_id: str, *, aliases=()):
        prior_records = self.records(action.source_identity)
        if any(v.get("phase") != "COMMITTED" for v in prior_records):
            raise Hold("FAMILY_NO_RETRY")
        if action.operation == "CREATE":
            if prior_records:
                raise Hold("FAMILY_CREATE_ALREADY_ATTEMPTED")
            if (not aliases or any(type(alias) is not str or not alias for alias in aliases)
                    or len(set(aliases)) != len(aliases)):
                raise Hold("FAMILY_ALIASES_INVALID")
            for prior_path in self.root.glob("*.json"):
                if prior_path.is_symlink() or prior_path.stat().st_mode & 0o077:
                    raise Hold("FAMILY_JOURNAL_UNVERIFIED")
                try:
                    prior = json.loads(prior_path.read_text())
                except (OSError, ValueError):
                    raise Hold("FAMILY_JOURNAL_UNVERIFIED") from None
                if (type(prior) is not dict or prior.get("schema") != 1
                        or prior.get("phase") not in {"PENDING", "COMMITTED"}
                        or type(prior.get("source_identity")) is not str
                        or type(prior.get("event_id")) is not str
                        or type(prior.get("aliases", [])) is not list
                        or any(type(alias) is not str for alias in
                               prior.get("aliases", []))):
                    raise Hold("FAMILY_JOURNAL_UNVERIFIED")
                if (prior["source_identity"] == action.source_identity
                        or prior["event_id"] == event_id
                        or set(prior["aliases"]) & set(aliases)):
                    raise Hold("FAMILY_CREATE_ALREADY_ATTEMPTED")
        path = self._path(action.source_identity, action.operation, fingerprint)
        if path.exists() or path.is_symlink():
            raise Hold("FAMILY_ACTION_ALREADY_ATTEMPTED")
        _write(path, {"schema": 1, "phase": "PENDING", "operation": action.operation,
                      "source_identity": action.source_identity, "event_id": event_id,
                      "fingerprint": fingerprint, "aliases": list(aliases)})
        return path

    def commit(self, path: Path, event_id: str):
        value = json.loads(path.read_text())
        if value.get("phase") != "PENDING" or value.get("event_id") != event_id:
            raise Hold("FAMILY_JOURNAL_UNVERIFIED")
        _write(path, {**value, "phase": "COMMITTED", "readback": "VERIFIED_COMMITTED"})


class AbsenceJournal(FamilyJournal):
    """Durable first complete absence, separate from Calendar write intents."""
    def state(self, identity: str) -> dict | None:
        path = self.root / (hashlib.sha256(identity.encode()).hexdigest() + ".json")
        if path.is_symlink():
            raise Hold("ABSENCE_JOURNAL_UNVERIFIED")
        if not path.exists():
            return None
        if path.stat().st_mode & 0o077:
            raise Hold("ABSENCE_JOURNAL_UNVERIFIED")
        try:
            value = json.loads(path.read_text())
            if (not isinstance(value, dict) or set(value) != {
                    "schema", "source_identity", "event_id", "first_absent_at"}
                    or value["schema"] != 1 or value["source_identity"] != identity
                    or not isinstance(value["event_id"], str)
                    or not isinstance(value["first_absent_at"], (str, type(None)))):
                raise ValueError
            return value
        except (OSError, ValueError, KeyError, TypeError):
            raise Hold("ABSENCE_JOURNAL_UNVERIFIED") from None

    def record(self, identity: str, event_id: str, first_absent_at: datetime | None):
        path = self.root / (hashlib.sha256(identity.encode()).hexdigest() + ".json")
        if path.is_symlink():
            raise Hold("ABSENCE_JOURNAL_UNVERIFIED")
        _write(path, {"schema": 1, "source_identity": identity,
                      "event_id": event_id,
                      "first_absent_at": first_absent_at.isoformat() if first_absent_at else None})


def observe_absences(config: Config, sources: tuple[Activity | CalendarOnlyActivity, ...],
                     copies: tuple[dict, ...], source_reads: dict[str, str],
                     direct_presence: dict[str, tuple[str, ...]],
                     journal: AbsenceJournal, family_journal: FamilyJournal, *,
                     now: datetime) -> tuple[CalendarOnlyActivity, ...]:
    """Only complete feeds and exact owned copies can start or finish absence."""
    if not config.calendar_only_sources:
        return ()
    if now.tzinfo is None:
        raise Hold("ABSENCE_CLOCK_UNVERIFIED")
    from direct_ical import _window
    window_start, window_end = _window(now, ZoneInfo(config.timezone))
    configured = {row.source_id: row for row in config.calendar_only_sources}
    present_sources = {source.identity: source for source in sources}
    candidates = []
    seen_copy_ids, seen_identities = set(), set()
    for copy in copies:
        if not isinstance(copy, dict):
            raise Hold("ABSENCE_COPY_UNVERIFIED")
        private = copy.get("extendedProperties", {}).get("private", {}) if isinstance(
            copy.get("extendedProperties"), dict) else {}
        if not isinstance(private, dict) or private.get("marker") != MARKER or private.get(
                "source_type") != "calendar_only":
            continue
        try:
            identity = private["source_identity"]
            source_id = identity.split(":", 2)[1]
            row = configured[source_id]
            uid, occurrence = private["source_uid"], private["occurrence_id"]
            children = tuple(private["child_ids"])
            start = datetime.fromisoformat(copy["start"]["dateTime"].replace("Z", "+00:00"))
            end = datetime.fromisoformat(copy["end"]["dateTime"].replace("Z", "+00:00"))
            event_id = copy["id"]
            if (not isinstance(event_id, str) or not event_id
                    or copy.get("calendar_id") != config.family_calendar_id
                    or copy.get("status") not in {"confirmed", "cancelled"}
                    or not isinstance(occurrence, str)
                    or not isinstance(private["original_title"], str)
                    or not isinstance(copy.get("location"), str)
                    or identity in seen_identities or event_id in seen_copy_ids):
                raise ValueError
            candidate = calendar_only_activity(config, row.source_id, uid=uid,
                occurrence_id=occurrence or None, child_ids=children,
                original_title=private["original_title"], start=start, end=end,
                location=copy["location"], status="cancelled")
            if candidate.identity != identity or not _matches(candidate, copy):
                raise ValueError
            receipt = family_journal.committed_create(identity)
            if (receipt is None or receipt.get("event_id") != event_id
                    or receipt.get("readback") != "VERIFIED_COMMITTED"):
                raise ValueError
        except (KeyError, IndexError, TypeError, ValueError, AttributeError, Hold):
            raise Hold("ABSENCE_COPY_UNVERIFIED") from None
        seen_copy_ids.add(event_id)
        seen_identities.add(identity)
        if (not window_start <= start < window_end or start < now
                or copy["status"] == "cancelled"):
            continue
        key = "calendar_only:" + source_id
        if source_reads.get(key) != "complete" or source_id not in direct_presence:
            raise Hold("ABSENCE_SOURCE_INCOMPLETE")
        if any((other.uid if isinstance(other, CalendarOnlyActivity) else other.ical_uid) == uid
               and (not isinstance(other, CalendarOnlyActivity) or other.source_id != source_id)
               for other in sources):
            raise Hold("ABSENCE_SOURCE_CONFLICT")
        candidates.append((candidate, event_id, identity in direct_presence[source_id]
                           or identity in present_sources))
    due = []
    with journal.locked():
        updates = []
        for candidate, event_id, present in candidates:
            state = journal.state(candidate.identity)
            if state is not None and state["event_id"] != event_id:
                raise Hold("ABSENCE_JOURNAL_UNVERIFIED")
            if present:
                if state is not None and state["first_absent_at"] is not None:
                    updates.append((candidate.identity, event_id, None))
                continue
            try:
                first = (datetime.fromisoformat(state["first_absent_at"])
                         if state and state["first_absent_at"] else now)
                if first.tzinfo is None or first.astimezone(UTC) > now.astimezone(UTC):
                    raise ValueError
            except (ValueError, TypeError):
                raise Hold("ABSENCE_JOURNAL_UNVERIFIED") from None
            if state is None or state["first_absent_at"] is None:
                updates.append((candidate.identity, event_id, first))
            if (now.astimezone(UTC) - first.astimezone(UTC) >= timedelta(days=7)
                    or now <= candidate.start <= now + timedelta(days=7)):
                due.append(candidate)
        for identity, event_id, first in updates:
            journal.record(identity, event_id, first)
    return tuple(due)


def execute_one(config: Config, source: Activity | CalendarOnlyActivity, action: Action, transport,
                journal: FamilyJournal, *, source_complete: bool,
                destination_complete: bool, no_bindings=None, rsvp_journal=None,
                production_owned=None):
    """One local transport call after durable intent; any uncertainty is NO_RETRY."""
    if action.operation not in {"CREATE", "UPDATE", "CANCEL"}:
        raise Hold("FAMILY_ACTION_NOT_WRITABLE")
    with journal.locked():
        copies = tuple(transport.list_events())
        fresh = plan(config, (source,), copies, source_complete=source_complete,
                     destination_complete=destination_complete,
                     no_bindings=no_bindings, rsvp_journal=rsvp_journal,
                     family_journal=journal, production_owned=production_owned)
        if fresh != (action,):
            raise Hold("FAMILY_FRESH_PLAN_MISMATCH")
        desired = _projection(config, source)
        fingerprint = hashlib.sha256(json.dumps(desired, sort_keys=True).encode()).hexdigest()
        event_id = action.event_id or hashlib.sha256(
            (config.family_calendar_id + "\0" + source.identity).encode()).hexdigest()[:32]
        prior = transport.get_exact(event_id) if action.event_id else None
        if action.event_id and (not isinstance(prior, dict) or prior.get("etag") is None
                                or prior.get("calendar_id") != config.family_calendar_id):
            raise Hold("FAMILY_DESTINATION_CHANGED")
        if action.event_id:
            listed = [copy for copy in copies if copy["id"] == event_id]
            if (len(listed) != 1 or any(prior.get(key) != value
                                        for key, value in listed[0].items())):
                raise Hold("FAMILY_DESTINATION_CHANGED")
        if action.operation in {"UPDATE", "CANCEL"}:
            receipt = journal.committed_create(source.identity)
            if (receipt is None or receipt.get("event_id") != event_id
                    or receipt.get("readback") != "VERIFIED_COMMITTED"
                    or prior.get("id") != event_id or prior.get("status") != "confirmed"
                    or not _matches(source, prior)):
                raise Hold("FAMILY_OWNERSHIP_UNVERIFIED")
        if (action.operation == "CANCEL" and
                not (_matches(source, prior) and prior.get("status") == "confirmed"
                     if isinstance(source, CalendarOnlyActivity)
                     else _projection_matches(prior, desired))):
            raise Hold("FAMILY_CANCEL_TARGET_CHANGED")
        if isinstance(source, Activity):
            aliases = ("source:" + source.identity, "uid:" + source.ical_uid,
                       "occurrence:" + source.child_id + ":" + source.start.isoformat())
        else:
            aliases = ("source:" + source.identity,
                       "uid:" + source.source_id + ":" + source.uid + ":" +
                       (source.occurrence_id or ""),
                       "occurrence:" + ",".join(source.child_ids) + ":" +
                       source.start.isoformat())
        path = journal.reserve(action, fingerprint, event_id,
                               aliases=aliases if action.operation == "CREATE" else ())
        try:
            if action.operation == "CREATE":
                transport.create_once(event_id, desired)
            elif action.operation == "UPDATE":
                transport.update_exact(event_id, prior["etag"], desired)
            else:
                transport.cancel_exact(event_id, prior["etag"])
            verified = transport.get_exact(event_id)  # independent readback
            if action.operation == "CANCEL":
                if (not isinstance(verified, dict) or verified.get("status") != "cancelled"
                        or verified.get("id") != event_id):
                    raise Hold("FAMILY_READBACK_UNVERIFIED")
            elif not isinstance(verified, dict) or verified.get("id") != event_id or not _projection_matches(verified, desired):
                raise Hold("FAMILY_READBACK_UNVERIFIED")
            journal.commit(path, event_id)
        except Exception:
            raise Hold("FAMILY_UNCERTAIN_NO_RETRY") from None
        return event_id
