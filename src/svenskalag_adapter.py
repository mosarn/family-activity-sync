"""Svenskalag invitation identity and independent personal-panel readback.

No network entry point. Browser transport is injected so offline simulations
cannot contact a club. Unknown layouts and redirects fail closed.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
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
    sender: str
    hosts: tuple[str, ...]
    route_prefix: str | None = None


@dataclass(frozen=True)
class Config:
    timezone: str
    teams: tuple[Team, ...]


def load_config(path: Path) -> Config:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise Hold("CONFIG_SCHEMA_INVALID") from None
    if not isinstance(data, dict) or set(data) != {"timezone", "svenskalag_teams"}:
        raise Hold("CONFIG_SCHEMA_INVALID")
    try:
        ZoneInfo(data["timezone"])
        rows = data["svenskalag_teams"]
        if not isinstance(rows, list) or not rows:
            raise ValueError
        teams = []
        for row in rows:
            required = {"team_id", "child_id", "child_name", "sender", "hosts"}
            if set(row) not in (required, required | {"route_prefix"}):
                raise ValueError
            for key in ("team_id", "child_id", "child_name", "sender"):
                if not isinstance(row[key], str) or not row[key].strip() or len(row[key]) > 150:
                    raise ValueError
            hosts = row["hosts"]
            if (not isinstance(hosts, list) or not hosts or len(hosts) > 5
                    or any(not isinstance(host, str) or not re.fullmatch(
                        r"[a-z0-9]+(?:[.-][a-z0-9]+)+", host) for host in hosts)):
                raise ValueError
            prefix = row.get("route_prefix")
            if prefix is not None and (not isinstance(prefix, str)
                                       or not re.fullmatch(r"/[a-z0-9_-]+", prefix)):
                raise ValueError
            teams.append(Team(row["team_id"], row["child_id"], row["child_name"],
                              row["sender"], tuple(hosts), prefix))
        if len({t.team_id for t in teams}) != len(teams):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise Hold("CONFIG_SCHEMA_INVALID") from None
    return Config(data["timezone"], tuple(teams))


def _personal_url(url: str, team: Team) -> bool:
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and parts.hostname in team.hosts
                and not parts.username and not parts.password and parts.port is None
                and not parts.query and not parts.fragment and
                bool(re.fullmatch(r"/anmalan/[A-Za-z0-9_-]{6,}/?", parts.path)))
    except (TypeError, ValueError):
        return False


class _Visible(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self.words, self.skip = [], [], 0

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs).get("href"))
        if tag in {"script", "style"}:
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.words.append(data)


_MONTH = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "maj": 5, "jun": 6,
          "jul": 7, "aug": 8, "sep": 9, "okt": 10, "nov": 11, "dec": 12}
_WEEKDAY = {"mån": 0, "tis": 1, "ons": 2, "tor": 3, "fre": 4, "lör": 5, "sön": 6}


def parse_invitation(config: Config, *, sender: str, subject: str, html: str,
                     authenticated: bool, received_at: datetime) -> Invitation:
    """Parse the observed Swedish HTML shape; auth comes from mail transport."""
    if not authenticated or received_at.tzinfo is None:
        raise Hold("SENDER_UNVERIFIED")
    teams = [team for team in config.teams if team.sender == sender]
    if not teams:
        raise Hold("TEAM_UNVERIFIED")
    if len(teams) == 1:
        return _parse_for_team(config, teams[0], subject, html, received_at)
    matches = []
    for team in teams:
        try:
            matches.append(_parse_for_team(config, team, subject, html, received_at))
        except Hold:
            continue
    if len(matches) != 1:
        raise Hold("TEAM_UNVERIFIED")
    return matches[0]


def _parse_for_team(config: Config, team: Team, subject: str, html: str,
                    received_at: datetime) -> Invitation:
    parser = _Visible()
    try:
        parser.feed(html)
    except Exception:
        raise Hold("INVITATION_BODY_UNVERIFIED") from None
    if len(parser.links) != 1 or not _personal_url(parser.links[0], team):
        raise Hold("PERSONAL_LINK_UNVERIFIED")
    text = " ".join(" ".join(parser.words).split())
    subject_match = re.fullmatch(r"Kallelse till (.+), (mån|tis|ons|tors?|fre|lör|sön) (\d{1,2}) (\w{3})\.", subject)
    body = re.fullmatch(
        re.escape(team.child_name) +
        r" är kallad till: (.+?), (mån|tis|ons|tor|fre|lör|sön) (\d{1,2}) (\w{3}) "
        r"kl\. (\d{2}:\d{2}) \(Samling: .*?\) Plats: (.+?) "
        r"Svara senast (mån|tis|ons|tor|fre|lör|sön) (\d{1,2}) (\w{3}) "
        r"kl\. (\d{2}:\d{2})\. (?:Meddelande: .*? )?Kan du närvara\? "
        r"Svara på: .*? Denna kallelse är skickad via Svenskalag\.se\.", text)
    if not subject_match or not body:
        raise Hold("INVITATION_BODY_UNVERIFIED")
    activity, weekday, day_number, month, at, location, deadline_weekday, deadline_day, deadline_month, deadline_at = body.groups()
    if (subject_match[1].casefold() != activity.casefold()
            or subject_match[2].replace("tors", "tor") != weekday
            or (subject_match[3], subject_match[4]) != (day_number, month)
            or not location.strip()):
        raise Hold("INVITATION_MISMATCH")
    try:
        zone = ZoneInfo(config.timezone)
        received = received_at.astimezone(zone)
        possible = [datetime(year, _MONTH[month], int(day_number),
                    int(at[:2]), int(at[3:]), tzinfo=zone)
                    for year in (received.year, received.year + 1)]
        candidates = [d for d in possible if d.weekday() == _WEEKDAY[weekday]
                      and received <= d <= received + timedelta(days=180)]
        if len(candidates) != 1:
            raise ValueError
        starts = candidates[0]
        deadline = datetime(starts.year, _MONTH[deadline_month], int(deadline_day),
                            int(deadline_at[:2]), int(deadline_at[3:]), tzinfo=zone)
        if deadline > starts:
            deadline = deadline.replace(year=starts.year - 1)
        if deadline.weekday() != _WEEKDAY[deadline_weekday] or not received < deadline < starts:
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise Hold("INVITATION_TIME_UNVERIFIED") from None
    url = parser.links[0]
    identity = hashlib.sha256(url.encode()).hexdigest()
    return Invitation(team.child_id, team.child_name, team.team_id, activity,
                      starts, location, deadline, url, identity,
                      question_id(team.child_id, identity))


def validate_invitation(config: Config, invitation: Invitation) -> bool:
    teams = [t for t in config.teams if t.team_id == invitation.team_id
             and t.child_id == invitation.child_id and t.child_name == invitation.child_name]
    return (len(teams) == 1 and _personal_url(invitation.personal_url, teams[0])
            and invitation.identity == hashlib.sha256(invitation.personal_url.encode()).hexdigest()
            and invitation.question_id == question_id(invitation.child_id, invitation.identity)
            and bool(invitation.activity and invitation.location)
            and invitation.starts_at.tzinfo is not None and invitation.deadline.tzinfo is not None)


def read_snapshot(config: Config, invitation: Invitation, *, final_url: str,
                  page_text: str, rows: list[dict],
                  require_route_prefix: bool = True) -> Observation:
    """Classify exactly one named member row and complete activity evidence."""
    if not validate_invitation(config, invitation) or len(rows) != 1:
        raise Hold("PERSONAL_PANEL_UNVERIFIED")
    team = next(t for t in config.teams if t.team_id == invitation.team_id)
    source, target = urlsplit(invitation.personal_url), urlsplit(final_url)
    if (target.scheme != "https" or target.hostname != source.hostname
            or target.username or target.password or target.port is not None
            or (require_route_prefix and (not team.route_prefix or target.query or target.fragment
                or not re.fullmatch(re.escape(team.route_prefix) +
                    r"/(?:aktivitet|match)/[^/]+/[^/]+/[^/]+/?", target.path)))):
        raise Hold("PERSONAL_ROUTE_UNVERIFIED")
    row = rows[0]
    if (not row.get("member_id") or not isinstance(row.get("status_rows"), list)
            or len(row["status_rows"]) != 1
            or invitation.child_name.casefold() not in row["status_rows"][0].casefold()):
        raise Hold("PERSONAL_PANEL_UNVERIFIED")
    normalized = " ".join(page_text.casefold().split())
    for value in (invitation.child_name, invitation.activity, invitation.location,
                  *invitation.team_id.split()):
        if value.casefold() not in normalized:
            raise Hold("INVITATION_MISMATCH")
    local = invitation.starts_at.astimezone(ZoneInfo(config.timezone))
    months = ("januari", "februari", "mars", "april", "maj", "juni", "juli",
              "augusti", "september", "oktober", "november", "december")
    weekdays = ("måndag", "tisdag", "onsdag", "torsdag", "fredag", "lördag", "söndag")
    if (not re.search(rf"\b{weekdays[local.weekday()]} {local.day} "
                      rf"(?:{months[local.month - 1]}|{months[local.month - 1][:3]}),?"
                      rf"\s*{local:%H:%M}\b", normalized)):
        raise Hold("INVITATION_MISMATCH")
    badges = row.get("badges")
    controls = row.get("controls")
    if not isinstance(badges, list) or any(not isinstance(b, dict) for b in badges):
        raise Hold("PERSONAL_PANEL_UNVERIFIED")
    labels = [(b.get("text"), set(b.get("classes", []))) for b in badges]
    if (len(labels) != 2 or labels[0][0] != "Kallad"
            or "sl-badge" not in labels[0][1]):
        raise Hold("PERSONAL_PANEL_UNVERIFIED")
    pending = controls == {"yes": 1, "no": 1, "comment": 1, "save": 1}
    saved = controls == {"yes": 0, "no": 0, "comment": 0, "save": 0}
    if (pending and row.get("selected") == {"yes": 0, "no": 0}
            and labels[1][0] == "Ej svarat" and "sl-badge" in labels[1][1]):
        status = "PENDING"
    elif saved and row.get("selected") == {"yes": 0, "no": 0} and labels[1][0] == "Kommer" and "sl-badge-success" in labels[1][1]:
        status = "YES"
    elif saved and row.get("selected") == {"yes": 0, "no": 0} and labels[1][0] == "Kan ej" and "sl-badge-danger" in labels[1][1]:
        status = "NO"
    else:
        raise Hold("PERSONAL_STATUS_UNVERIFIED")
    return Observation(status, row["member_id"], final_url, pending)


_ROW_SNAPSHOT = """child => {
  const visible = e => !!(e.getClientRects().length &&
    getComputedStyle(e).visibility !== 'hidden');
  const rows = [...document.querySelectorAll(
    '#attendanceBox > .content-block > table.content-block-table > tbody[data-memberid]')]
    .filter(t => [...t.querySelectorAll('tr.reply-status')].some(r =>
      r.innerText.includes(child)));
  return {page_text: document.body.innerText, rows: rows.map(t => ({
    member_id: t.getAttribute('data-memberid'),
    status_rows: [...t.querySelectorAll('tr.reply-status')].map(r => r.innerText),
    badges: [...t.querySelectorAll('tr.reply-status span.sl-badge')].map(b => ({
      text: b.innerText.trim(), classes: [...b.classList]})),
    controls: {
      yes: [...t.querySelectorAll('label.reply-button.accept')].filter(visible).length,
      no: [...t.querySelectorAll('label.reply-button.decline')].filter(visible).length,
      comment: [...t.querySelectorAll('input[type=text][name=comment]')].filter(visible).length,
      save: [...t.querySelectorAll('input[type=button].save-reply')].filter(visible).length
    },
    selected: {
      yes: [...t.querySelectorAll('label.reply-button.accept')].filter(e =>
        visible(e) && (e.classList.contains('active') || e.classList.contains('selected') ||
        e.querySelector('input:checked'))).length,
      no: [...t.querySelectorAll('label.reply-button.decline')].filter(e =>
        visible(e) && (e.classList.contains('active') || e.classList.contains('selected') ||
        e.querySelector('input:checked'))).length
    }
  }))};
}"""


class BrowserProvider:
    """Injected fresh browser contexts; no default network or login setup."""
    def __init__(self, config: Config, page_factory, *, require_route_prefix: bool = True):
        self.config, self.page_factory = config, page_factory
        self.require_route_prefix = require_route_prefix
        self.attempted = False

    def _observe(self, page, invitation):
        snapshot = page.evaluate(_ROW_SNAPSHOT, invitation.child_name)
        return read_snapshot(self.config, invitation, final_url=page.url,
                             page_text=snapshot["page_text"], rows=snapshot["rows"],
                             require_route_prefix=self.require_route_prefix)

    def inspect(self, invitation):
        with self.page_factory() as page:
            page.goto(invitation.personal_url, wait_until="domcontentloaded", timeout=20000)
            page.wait_for_function("child => [...document.querySelectorAll('tbody[data-memberid] tr.reply-status')].some(r => r.innerText.includes(child))",
                                   arg=invitation.child_name, timeout=15000)
            return self._observe(page, invitation)

    def readback(self, invitation):
        return self.inspect(invitation)  # A new browser context, never the Save page.

    def save(self, invitation, decision, before, *, comment, checkpoint):
        if self.attempted:
            raise Hold("SUBMISSION_ATTEMPT_BLOCKED")
        if decision not in {"YES", "NO"} or decision == "NO" and not comment.strip():
            raise Hold("DECISION_INVALID")
        self.attempted = True  # Consumed before any browser interaction.
        with self.page_factory() as page:
            checkpoint("BROWSER_READY")
            page.goto(invitation.personal_url, wait_until="domcontentloaded", timeout=20000)
            checkpoint("PAGE_LOADED")
            page.wait_for_function("child => [...document.querySelectorAll('tbody[data-memberid] tr.reply-status')].some(r => r.innerText.includes(child))",
                                   arg=invitation.child_name, timeout=15000)
            fresh = self._observe(page, invitation)
            if fresh != before or fresh.status != "PENDING" or not fresh.controls:
                raise Hold("PROVIDER_STATE_UNVERIFIED")
            panel = page.locator(
                '#attendanceBox > .content-block > table.content-block-table > tbody[data-memberid]')
            panel = panel.filter(has=page.locator('tr.reply-status').get_by_text(
                invitation.child_name, exact=False))
            if panel.count() != 1 or panel.get_attribute("data-memberid") != before.member_id:
                raise Hold("PERSONAL_PANEL_UNVERIFIED")
            yes = panel.locator('label.reply-button.accept:visible')
            no = panel.locator('label.reply-button.decline:visible')
            save = panel.locator('input[type=button].save-reply:visible')
            if yes.count() != 1 or no.count() != 1 or save.count() != 1:
                raise Hold("CONTROLS_UNVERIFIED")
            checkpoint("PARTICIPANT_VERIFIED")
            (yes if decision == "YES" else no).click(timeout=10000)
            page.wait_for_function("""args => {
              const rows = [...document.querySelectorAll('tbody[data-memberid]')]
                .filter(r => r.getAttribute('data-memberid') === args.member);
              if (rows.length !== 1) return false;
              const active = s => {const e=rows[0].querySelector(s);
                return e && (e.classList.contains('active') || e.classList.contains('selected') ||
                  e.querySelector('input:checked'));};
              return args.decision === 'YES' ?
                active('label.reply-button.accept') && !active('label.reply-button.decline') :
                active('label.reply-button.decline') && !active('label.reply-button.accept');
            }""", arg={"member": before.member_id, "decision": decision}, timeout=15000)
            checkpoint("ANSWER_SELECTED")
            if comment:
                field = panel.locator('input[type=text][name=comment]:visible')
                if field.count() != 1:
                    raise Hold("COMMENT_CONTROL_UNVERIFIED")
                field.fill(comment, timeout=10000)
                if field.input_value() != comment:
                    raise Hold("COMMENT_UNVERIFIED")
                checkpoint("COMMENT_ENTERED")
            if not save.is_enabled():
                raise Hold("SAVE_NOT_READY")
            checkpoint("SAVE_ENABLED")
            checkpoint("SAVE_ATTEMPTED")  # Durable before the sole click.
            save.click(timeout=10000)
            checkpoint("SAVE_RETURNED")
