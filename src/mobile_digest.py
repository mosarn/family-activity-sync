"""Small private Digest mobile form for first Svenskalag answers.

The form reads an existing SENT manifest. It does not send mail, issue links,
serve HTTP, or create provider credentials. Each selected row uses the existing
Digest binding and one-Save journal transaction.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping
from urllib.parse import parse_qs

from digest_svenskalag import FormAnswer, _adapter, _sent_binding, details_sha256, submit_digest_answer
from family_rsvp import Hold, Invitation, Journal
from svenskalag_adapter import Config
from sportadmin_adapter import Config as SportAdminConfig


@dataclass(frozen=True, repr=False)
class FormRow:
    ref: str
    invitation: Invitation
    sent_proof_sha256: str


@dataclass(frozen=True, repr=False)
class RowResult:
    ref: str
    child_name: str
    activity: str
    choice: str
    outcome: str


_REF = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")
_OUTCOME = {
    "CONFIRMED": "Confirmed with the synthetic provider.",
    "ALREADY_CONFIRMED": "Earlier answer remains confirmed; no new Save.",
    "HOLD_NO_RETRY": "Provider outcome needs review; no automatic retry.",
    "HOLD_NO_SAVE": "Answer could not be confirmed; no Save was attempted.",
    "HOLD_CONFLICT": "A different answer is already recorded; no new Save.",
    "LATER": "No answer requested.",
    "MISSING": "No answer was received for this activity.",
    "INVALID": "Invalid answer; no Save was attempted.",
}


def result_page(results: tuple[RowResult, ...], alert_status='NOT_NEEDED') -> str:
    esc = lambda value: html.escape(value, quote=True)
    cards = "".join(
        f"<section><strong>{esc(r.child_name)} · {esc(r.activity)}</strong>"
        f"<p>Choice: {esc(r.choice)}</p><p>{esc(_OUTCOME[r.outcome])}</p></section>"
        for r in results)
    alert = ('<p>Some responses need direct provider review. Warning status: '
             + esc(alert_status) + '.</p>' if alert_status != 'NOT_NEEDED' else '')
    return ("<!doctype html><html lang='en'><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<h1>Submission results</h1>" + cards + alert + "</html>")


def _record_matches(record: dict, row: FormRow, manifest_sha256: str) -> bool:
    inv = row.invitation
    binding = record.get("digest_binding")
    return (isinstance(binding, dict)
            and record.get("question_id") == inv.question_id
            and record.get("identity") == inv.identity
            and record.get("child_id") == inv.child_id
            and record.get("activity") == inv.activity
            and record.get("deadline") == inv.deadline.isoformat()
            and binding.get("manifest_sha256") == manifest_sha256
            and binding.get("row_ref") == row.ref
            and binding.get("question_id") == inv.question_id
            and binding.get("details_sha256") == details_sha256(inv)
            and binding.get("sent_proof_sha256") == row.sent_proof_sha256)


class MobileDigestForm:
    """A single-token view over exact response rows in one private manifest."""
    def __init__(self, *, config: Config, journal: Journal, manifest_path: Path,
                 manifest_sha256: str, token: str,
                 invitations: tuple[Invitation, ...], provider_for: Callable,
                 clock: Callable[[], datetime], owner_login: str | None = None,
                 sent_verifier=None, sportadmin_config: SportAdminConfig | None = None,
                 failure_alert=None):
        self.config, self.journal = config, journal
        self.manifest_path = Path(manifest_path)
        self.manifest_sha256, self.token = manifest_sha256, token
        self.invitations, self.provider_for, self.clock = invitations, provider_for, clock
        self.owner_login = owner_login
        self.sent_verifier = sent_verifier
        self.sportadmin_config = sportadmin_config
        self.failure_alert = failure_alert

    def _config_for(self, invitation: Invitation):
        valid = [config for config in (self.config, self.sportadmin_config)
                 if config is not None and _adapter(config, invitation)[1]]
        if len(valid) != 1:
            raise Hold("FORM_PROVIDER_AMBIGUOUS")
        return valid[0]

    def _rows(self) -> tuple[FormRow, ...]:
        if self.sent_verifier is None:
            raise Hold("GMAIL_SENT_PROOF_REQUIRED")
        proof = self.sent_verifier.verify(self.manifest_path, self.manifest_sha256,
                                          self.token)
        path = self.manifest_path
        if (not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077
                or path.parent.is_symlink() or path.parent.stat().st_mode & 0o077
                or not isinstance(self.manifest_sha256, str)):
            raise Hold("FORM_MANIFEST_UNVERIFIED")
        try:
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != self.manifest_sha256:
                raise Hold("FORM_MANIFEST_CHANGED")
            manifest = json.loads(raw)
            stored = manifest["rows"]
        except (OSError, ValueError, KeyError, TypeError):
            raise Hold("FORM_MANIFEST_UNVERIFIED") from None
        if not isinstance(stored, list):
            raise Hold("FORM_MANIFEST_UNVERIFIED")
        response = [r for r in stored if isinstance(r, dict) and r.get("section") == "RESPONSE"]
        if not response:
            raise Hold("FORM_ROWS_UNVERIFIED")
        invitations = {inv.question_id: inv for inv in self.invitations}
        if len(invitations) != len(self.invitations):
            raise Hold("FORM_INVITATION_DUPLICATE")
        result = []
        now = self.clock()
        for row in response:
            ref, questions = row.get("ref"), row.get("questions")
            if (not isinstance(ref, str) or not _REF.fullmatch(ref)
                    or not isinstance(questions, list) or len(questions) != 1
                    or not isinstance(questions[0], dict)):
                raise Hold("FORM_ROW_UNVERIFIED")
            inv = invitations.get(questions[0].get("question_id"))
            if inv is None:
                raise Hold("FORM_INVITATION_UNVERIFIED")
            config = self._config_for(inv)
            provider_name, _ = _adapter(config, inv)
            probe = FormAnswer(self.manifest_sha256, self.token, ref,
                               inv.question_id, inv.child_id, inv.activity, "YES")
            _sent_binding(path, inv, probe, now, provider_name=provider_name)
            result.append(FormRow(ref, inv, proof.fingerprint))
        if len(result) != len(invitations) or len({r.ref for r in result}) != len(result):
            raise Hold("FORM_ROWS_AMBIGUOUS")
        return tuple(result)

    def page(self) -> tuple[int, str]:
        try:
            rows = self._rows()
        except Exception:
            return 410, "<h1>Form expired or unavailable</h1>"
        esc = lambda value: html.escape(value, quote=True)
        parts = ["<!doctype html><html lang='en'><meta charset='utf-8'>",
                 "<meta name='viewport' content='width=device-width,initial-scale=1'>",
                 "<h1>RSVP form</h1><form method='post'>"]
        answerable = 0
        for row in rows:
            inv = row.invitation
            status = "Current status needs review."
            try:
                current = self.journal.read(inv)
                if current is not None and current.get("phase") != "REQUEST_SENT":
                    if (_record_matches(current, row, self.manifest_sha256)
                            and current.get("phase") == "COMMITTED" and
                            current.get("submission_diagnostic") == "VERIFIED_COMMITTED"):
                        status = current.get("decision", "Answer") + " already confirmed."
                    else:
                        status = "Earlier decision needs review."
                elif self.clock() >= min(inv.deadline, inv.starts_at):
                    status = "Response deadline has passed."
                else:
                    observed = self.provider_for(inv).inspect(inv)
                    if observed.status == "PENDING" and observed.controls:
                        status = "Awaiting response with the provider."
                        answerable += 1
                    elif observed.status in {"YES", "NO"}:
                        status = observed.status + " already recorded with the provider."
            except Exception:
                status = "Current status needs review."
            parts.append(f"<section><strong>{esc(inv.child_name)} · {esc(inv.activity)}</strong>"
                         f"<p>{esc(inv.starts_at.isoformat())} · {esc(inv.location)}</p>"
                         f"<p>{esc(status)}</p>")
            if status == "Awaiting response with the provider.":
                ref = esc(row.ref)
                for value, label in (("Y", "YES"), ("N", "NO"), ("L", "Later")):
                    parts.append(f'<label><input type="radio" name="d_{ref}" '
                                 f'value="{value}"{" checked" if value == "L" else ""}> '
                                 f'{label}</label>')
                parts.append(f'<label>NO reason<input type="text" name="c_{ref}" '
                             'maxlength="500"></label>')
            parts.append("</section>")
        if answerable:
            parts.append('<button type="submit">Submit</button>')
        else:
            parts.append("<p>No invitations can be answered now.</p>")
        parts.append("</form></html>")
        return 200, "".join(parts)

    def submit(self, fields: Mapping[str, list[str]]) -> tuple[int, tuple[RowResult, ...], str]:
        try:
            rows = self._rows()
        except Exception:
            return 410, (), "<h1>Form expired or unavailable</h1>"
        allowed = {prefix + "_" + row.ref for row in rows for prefix in ("d", "c")}
        if (not isinstance(fields, Mapping)
                or any(key not in allowed for key in fields)
                or any(not isinstance(values, list) or len(values) != 1
                       or not isinstance(values[0], str) for values in fields.values())):
            return 400, (), "<h1>Invalid form</h1>"
        results = []
        for row in rows:
            inv, ref = row.invitation, row.ref
            values = fields.get("d_" + ref)
            if values is None:
                results.append(RowResult(ref, inv.child_name, inv.activity, "Missing", "MISSING"))
                continue
            choice = values[0]
            comment = fields.get("c_" + ref, [""])[0].strip()
            decision = {"Y": "YES", "N": "NO", "L": "Later"}.get(choice)
            if (decision is None or len(comment) > 500 or any(c in comment for c in "\r\n|")
                    or decision == "NO" and not comment
                    or decision == "Later" and comment):
                results.append(RowResult(ref, inv.child_name, inv.activity, choice, "INVALID"))
                continue
            if decision == "Later":
                results.append(RowResult(ref, inv.child_name, inv.activity, decision, "LATER"))
                continue
            answer = FormAnswer(self.manifest_sha256, self.token, ref,
                                inv.question_id, inv.child_id, inv.activity,
                                decision, comment)
            try:
                existing = self.journal.read(inv)
                if existing is not None and not isinstance(existing, dict):
                    raise Hold("JOURNAL_UNVERIFIED")
            except Exception:
                results.append(RowResult(ref, inv.child_name, inv.activity,
                                         decision, "HOLD_NO_RETRY"))
                continue
            if existing is not None and existing.get("phase") != "REQUEST_SENT":
                same = (existing.get("decision") == decision and
                        existing.get("comment") == comment and
                        _record_matches(existing, row, self.manifest_sha256))
                if (same and existing.get("phase") == "COMMITTED" and
                        existing.get("submission_diagnostic") == "VERIFIED_COMMITTED"):
                    outcome = "ALREADY_CONFIRMED"
                elif existing.get("submission_intent") is not None:
                    outcome = "HOLD_NO_RETRY"
                else:
                    outcome = "HOLD_CONFLICT" if not same else "HOLD_NO_SAVE"
                results.append(RowResult(ref, inv.child_name, inv.activity, decision, outcome))
                continue
            started = False
            try:
                provider = self.provider_for(inv)
                started = True
                result = submit_digest_answer(self._config_for(inv), self.journal, inv,
                    self.manifest_path, answer, provider, now=self.clock(), execute=True,
                    sent_check=lambda: self.sent_verifier.verify(
                        self.manifest_path, self.manifest_sha256, self.token))
                outcome = "CONFIRMED" if result == "COMMITTED_" + decision else "HOLD_NO_RETRY"
            except Exception:
                try:
                    current = self.journal.read(inv)
                    outcome = ("HOLD_NO_RETRY" if isinstance(current, dict) and
                               current.get("submission_intent") is not None else "HOLD_NO_SAVE")
                except Exception:
                    outcome = "HOLD_NO_RETRY" if started else "HOLD_NO_SAVE"
            results.append(RowResult(ref, inv.child_name, inv.activity, decision, outcome))
        failures = [(row.child_name, row.activity, row.choice) for row in results
                    if row.choice in ('YES', 'NO') and
                    row.outcome in ('HOLD_NO_RETRY', 'HOLD_NO_SAVE')]
        alert_status = 'NOT_NEEDED'
        if failures and self.failure_alert is not None:
            try:
                alert_status = self.failure_alert(self.token, fields, failures)
            except Exception:
                alert_status = 'UNCERTAIN_NO_RETRY'
        return 200, tuple(results), result_page(tuple(results), alert_status)

    def __call__(self, environ, start_response):
        """Optional private WSGI boundary; never starts a listener itself."""
        path = environ.get("PATH_INFO", "")
        method = environ.get("REQUEST_METHOD", "")
        match = re.fullmatch(r"/form/([A-Za-z0-9_-]{24,128})", path)
        if (match is None or not isinstance(self.token, str)
                or not secrets.compare_digest(match[1], self.token)):
            code, body = 404, "Not found"
        elif (environ.get("REMOTE_ADDR") not in {"127.0.0.1", "::1"}
              or not isinstance(self.owner_login, str) or not self.owner_login
              or not isinstance(environ.get("HTTP_TAILSCALE_USER_LOGIN"), str)
              or not secrets.compare_digest(
                  environ.get("HTTP_TAILSCALE_USER_LOGIN", ""), self.owner_login)):
            code, body = 403, "Private access required"
        elif method == "GET":
            code, body = self.page()
        elif method == "POST":
            length = environ.get("CONTENT_LENGTH", "")
            if (environ.get("CONTENT_TYPE") != "application/x-www-form-urlencoded"
                    or not isinstance(length, str) or len(length) > 4
                    or not length.isdecimal()
                    or not 0 <= int(length) <= 4096):
                code, body = 400, "Invalid form"
            else:
                try:
                    raw = environ["wsgi.input"].read(int(length))
                    if len(raw) != int(length):
                        raise ValueError
                    fields = parse_qs(raw.decode("utf-8"), keep_blank_values=True)
                    code, _, body = self.submit(fields)
                except (KeyError, UnicodeError, ValueError, TypeError, OSError):
                    code, body = 400, "Invalid form"
        else:
            code, body = 405, "Method not allowed"
        payload = body.encode("utf-8")
        start_response(f"{code} {'OK' if code == 200 else 'Error'}", [
            ("Content-Type", "text/html; charset=utf-8"),
            ("Content-Length", str(len(payload))),
            ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer"),
            ("X-Content-Type-Options", "nosniff")])
        return [payload]
