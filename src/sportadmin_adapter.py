"""Configurable SportAdmin invitation and personal-status adapter.

No network entry point. A caller supplies authenticated mail and an injected
page transport. Unknown identities, layouts and redirects fail closed.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from family_rsvp import Hold, Invitation, Observation, question_id


@dataclass(frozen=True)
class Team:
    team_id: str
    child_id: str
    child_name: str
    member_name: str
    sender: str
    hosts: tuple[str, ...]
    route_prefix: str


@dataclass(frozen=True)
class Config:
    timezone: str
    teams: tuple[Team, ...]


def load_config(path: Path) -> Config:
    try:
        data = json.loads(Path(path).read_text())
        if not isinstance(data, dict) or set(data) != {"timezone", "sportadmin_teams"}:
            raise ValueError
        ZoneInfo(data["timezone"])
        rows = data["sportadmin_teams"]
        if not isinstance(rows, list) or not rows or len(rows) > 50:
            raise ValueError
        teams = []
        for row in rows:
            if not isinstance(row, dict) or set(row) != {
                "team_id", "child_id", "child_name", "member_name", "sender", "hosts", "route_prefix"
            }:
                raise ValueError
            for key in ("team_id", "child_id", "child_name", "member_name", "sender"):
                if not isinstance(row[key], str) or not 1 <= len(row[key].strip()) <= 150:
                    raise ValueError
            if not re.fullmatch(r"[^@\s]+@[^@\s]+", row["sender"]):
                raise ValueError
            hosts = row["hosts"]
            if not isinstance(hosts, list) or not 1 <= len(hosts) <= 5 or any(
                not isinstance(host, str) or not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)+", host)
                for host in hosts
            ):
                raise ValueError
            if row["route_prefix"] != "/calling":
                raise ValueError
            teams.append(Team(row["team_id"], row["child_id"], row["child_name"],
                              row["member_name"], row["sender"], tuple(hosts), row["route_prefix"]))
        if len({t.team_id for t in teams}) != len(teams):
            raise ValueError
        return Config(data["timezone"], tuple(teams))
    except (OSError, ValueError, KeyError, TypeError):
        raise Hold("CONFIG_SCHEMA_INVALID") from None


def _personal_url(raw: str, team: Team) -> str | None:
    try:
        p = urlsplit(raw)
        pieces = p.path.split("/")
        if (p.scheme != "https" or p.hostname not in team.hosts or p.port is not None
                or p.username or p.password or p.query or p.fragment or len(pieces) != 3
                or pieces[1] != team.route_prefix[1:]):
            return None
        native = str(uuid.UUID(pieces[2]))
        return native if pieces[2].lower() == native else None
    except (TypeError, ValueError, AttributeError):
        return None


class _Mail(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.words = [], []
    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs).get("href"))
    def handle_data(self, data):
        self.words.append(data)


_SUBJECT = re.compile(r"Kallelse (\S(?:[^\r\n]*?\S)?) (\d{4}-\d{2}-\d{2}) "
                      r"(\d{2}:\d{2}) för (\S(?:[^\r\n]*?\S)?)\Z")


def parse_invitation(config: Config, *, sender: str, subject: str, html: str,
                     authenticated: bool, received_at: datetime) -> Invitation:
    if not authenticated or not isinstance(received_at, datetime) or received_at.tzinfo is None:
        raise Hold("SENDER_UNVERIFIED")
    match = _SUBJECT.fullmatch(subject) if isinstance(subject, str) else None
    teams = [t for t in config.teams if t.sender == sender and match and
             t.member_name == match[4] and re.search(
                 r"(?<!\w)" + re.escape(t.team_id) + r"(?!\w)", match[1], re.I)]
    if len(teams) != 1:
        raise Hold("TEAM_OR_CHILD_UNVERIFIED")
    team = teams[0]
    reader = _Mail()
    try:
        reader.feed(html)
        if len(reader.links) != 1:
            raise ValueError
        native = _personal_url(reader.links[0], team)
        if native is None:
            raise ValueError
        words = " ".join(" ".join(reader.words).split())
        venue = re.search(r"\bPlats:\s*(.+?)\s+Svara senast:\s*", words)
        deadline = re.search(r"\bSvara senast:\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\b", words)
        if (not venue or not venue[1].strip() or not deadline
                or words.count("Plats:") != 1 or words.count("Svara senast:") != 1):
            raise ValueError
        zone = ZoneInfo(config.timezone)
        start = datetime.fromisoformat(match[2] + "T" + match[3]).replace(tzinfo=zone)
        due = datetime.fromisoformat(deadline[1].replace(" ", "T")).replace(tzinfo=zone)
        received = received_at.astimezone(zone)
        if not received < due <= start <= received + timedelta(days=180):
            raise ValueError
        # Reject ambiguous/nonexistent local times around DST changes.
        for stamp in (start, due):
            if stamp.astimezone(timezone.utc).astimezone(zone) != stamp:
                raise ValueError
            if stamp.replace(fold=1).utcoffset() != stamp.utcoffset():
                raise ValueError
        return Invitation(team.child_id, team.child_name, team.team_id, match[1],
                          start, venue[1].strip(), due, reader.links[0], native,
                          question_id(team.child_id, native, "SportAdmin"))
    except (ValueError, TypeError, KeyError, OverflowError):
        raise Hold("INVITATION_UNVERIFIED") from None


def validate_invitation(config: Config, invitation: Invitation) -> bool:
    teams = [t for t in config.teams if t.team_id == invitation.team_id and
             t.child_id == invitation.child_id and t.child_name == invitation.child_name]
    if len(teams) != 1:
        return False
    native = _personal_url(invitation.personal_url, teams[0])
    return (native is not None and native == invitation.identity and
            invitation.question_id == question_id(invitation.child_id, native, "SportAdmin") and
            bool(re.search(r"(?<!\w)" + re.escape(invitation.team_id) + r"(?!\w)",
                           invitation.activity, re.I)) and
            bool(invitation.location) and invitation.deadline.tzinfo is not None and
            invitation.starts_at.tzinfo is not None)


def read_snapshot(config: Config, invitation: Invitation, *, final_url: str,
                  member_name: str, heading: str, page_text: str,
                  tabs: list[dict], controls: dict) -> Observation:
    """Classify a browser snapshot only with one exact member in three tabs."""
    if not validate_invitation(config, invitation) or final_url != invitation.personal_url:
        raise Hold("PERSONAL_PAGE_UNVERIFIED")
    team = next(t for t in config.teams if t.team_id == invitation.team_id)
    if member_name != team.member_name or heading != invitation.activity.rsplit(":", 1)[-1].strip():
        raise Hold("PERSONAL_MEMBER_UNVERIFIED")
    normalized = " ".join(page_text.casefold().split())
    for value in (team.team_id, invitation.location, invitation.starts_at.strftime("%Y-%m-%d %H:%M"),
                  invitation.deadline.strftime("%Y-%m-%d %H:%M")):
        if value.casefold() not in normalized:
            raise Hold("PERSONAL_ACTIVITY_UNVERIFIED")
    expected = {"Ej svarat": "PENDING", "Kommer ej": "NO", "Kommer": "YES"}
    if (not isinstance(tabs, list) or len(tabs) != 3 or
            {t.get("label") for t in tabs if isinstance(t, dict)} != set(expected)):
        raise Hold("PERSONAL_STATUS_UNVERIFIED")
    present = []
    for tab in tabs:
        members = tab.get("members")
        if (not isinstance(members, list) or any(not isinstance(m, str) for m in members)
                or tab.get("count") != len(members) or members.count(member_name) > 1):
            raise Hold("PERSONAL_STATUS_UNVERIFIED")
        if member_name in members:
            present.append(expected[tab["label"]])
    if len(present) != 1:
        raise Hold("PERSONAL_STATUS_UNVERIFIED")
    status = present[0]
    pending_controls = controls == {"yes": True, "no": True, "save": True}
    saved_controls = controls == {"yes": False, "no": False, "save": False}
    if not (pending_controls if status == "PENDING" else saved_controls):
        raise Hold("PERSONAL_CONTROLS_UNVERIFIED")
    return Observation(status, member_name, final_url, pending_controls)


class SportAdminProvider:
    """Thin wrapper over an injected browser: inspect, one Save, fresh readback."""
    def __init__(self, config: Config, browser):
        self.config, self.browser = config, browser

    def inspect(self, invitation: Invitation) -> Observation:
        return read_snapshot(self.config, invitation, **self.browser.snapshot(invitation))

    def save(self, invitation: Invitation, decision: str, before: Observation, *, comment: str, checkpoint):
        if decision not in {"YES", "NO"} or not before.controls or not validate_invitation(self.config, invitation):
            raise Hold("SAVE_UNVERIFIED")
        current = self.inspect(invitation)
        if current != before:
            raise Hold("SAVE_PREFLIGHT_CHANGED")
        checkpoint("PARTICIPANT_VERIFIED")
        self.browser.select(invitation, decision, comment)
        checkpoint("ANSWER_SELECTED")
        checkpoint("SAVE_ATTEMPTED")
        self.browser.save(invitation)
        checkpoint("SAVE_RETURNED")

    def readback(self, invitation: Invitation) -> Observation:
        return self.inspect(invitation)
