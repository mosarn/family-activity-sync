"""Synthetic two-row Digest/mobile OSA without network or real journals."""
from __future__ import annotations

import hashlib
import base64
import copy
import io
import json
import tempfile
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import urlencode

import pytest

from digest_svenskalag import details_sha256
from family_rsvp import Journal, Observation
from gmail_sent import GmailSentVerifier
from mobile_digest import MobileDigestForm, RowResult, result_page
from svenskalag_adapter import Config, Team, parse_invitation
from sportadmin_adapter import (Config as SportConfig, Team as SportTeam,
                                SportAdminProvider, parse_invitation as parse_sport,
                                read_snapshot as read_sport_snapshot,
                                load_config as load_sport_config,
                                validate_invitation as validate_sport)


ZONE = ZoneInfo("Europe/Stockholm")
TOKEN = "synthetic-shared-form-token-123456789"


class LocalProvider:
    def __init__(self, journal, invitation, *, uncertain=False):
        self.journal, self.invitation = journal, invitation
        self.uncertain = uncertain
        self.status, self.saves, self.readbacks = "PENDING", 0, 0
        self.intent_before_save = False
        self.final_url = ("https://club.example.invalid/" +
                          ("team-a" if invitation.child_id == "child-a" else "team-b") +
                          "/aktivitet/123/456/789")

    def inspect(self, invitation):
        assert invitation == self.invitation
        return Observation(self.status, "member-" + invitation.child_id,
                           self.final_url, self.status == "PENDING")

    def save(self, invitation, decision, before, *, comment, checkpoint):
        self.saves += 1
        record = self.journal.read(invitation)
        self.intent_before_save = (record["submission_intent"]["decision"] == decision
                                   and record["submission_stage"] == "BEFORE_SAVE")
        checkpoint("SAVE_ATTEMPTED")
        if self.uncertain:
            raise TimeoutError("synthetic uncertain Save")
        self.status = decision
        checkpoint("SAVE_RETURNED")

    def readback(self, invitation):
        self.readbacks += 1
        return Observation(self.status, "member-" + invitation.child_id,
                           self.final_url, False)


@pytest.fixture
def setup():
    config = Config("Europe/Stockholm", (
        Team("Exempel IF P12", "child-a", "Barn A", "Exempel IF - P12",
             ("club.example.invalid",), "/team-a"),
        Team("Exempel IF F10", "child-b", "Barn B", "Exempel IF - F10",
             ("club.example.invalid",), "/team-b")))
    cases = (
        (config.teams[0], "Träning", "tor 21 nov", "17:00", "ons 20 nov", "12:00",
         "Exempelhallen", "synthetic123"),
        (config.teams[1], "Lagkväll", "fre 22 nov", "18:00", "tor 21 nov", "12:00",
         "Exempelsalen", "synthetic456"))
    invitations = []
    for team, activity, day, at, deadline_day, deadline_at, location, link_id in cases:
        url = "https://club.example.invalid/anmalan/" + link_id
        body = (f"<p>{team.child_name} är kallad till: {activity}, {day.replace('tors ', 'tor ')} "
                f"kl. {at} (Samling: 16:30) Plats: {location} "
                f"Svara senast {deadline_day} kl. {deadline_at}. "
                f"Kan du närvara? Svara på: <a href='{url}'>Svara</a> "
                "Denna kallelse är skickad via Svenskalag.se.</p>")
        invitations.append(parse_invitation(config, sender=team.sender,
            subject=f"Kallelse till {activity}, {day}.", html=body,
            authenticated=True, received_at=datetime(2030, 11, 19, 10, tzinfo=ZONE)))
    with tempfile.TemporaryDirectory() as tmp:
        private = Path(tmp) / "private"
        private.mkdir(mode=0o700)
        journal_root = private / "journal"
        journal_root.mkdir(mode=0o700)
        journal = Journal(journal_root)
        mime = hashlib.sha256(b"synthetic-digest-mail").hexdigest()
        sent_at = datetime(2030, 11, 20, 9, tzinfo=ZONE)
        gmail_id = "synthetic-gmail-id"
        thread_id = "synthetic-thread-id"
        rfc_id = "<synthetic-digest@example.invalid>"
        subject = "Synthetic Family Digest"
        form_url = "https://family.example.invalid/form/" + TOKEN
        rows = [{"ref": "row-a" if i == 0 else "row-b", "section": "RESPONSE",
                 "provider": "Svenskalag", "provider_status": "PENDING",
                 "form_token_sha256": hashlib.sha256(TOKEN.encode()).hexdigest(),
                 "questions": [{"question_id": inv.question_id, "identity": inv.identity,
                                "details_sha256": details_sha256(inv)}]}
                for i, inv in enumerate(invitations)]
        manifest = {"schema": 1, "kind": "FAMILY_DIGEST_RESPONSE", "phase": "SENT",
                    "digest_id": "D-" + mime, "mime_sha256": mime,
                    "sent_id": gmail_id, "gmail_id": gmail_id,
                    "thread_id": thread_id, "rfc_message_id": rfc_id,
                    "sender": "sender@example.invalid",
                    "recipient": "family@example.invalid", "subject": subject,
                    "form_token_sha256": hashlib.sha256(TOKEN.encode()).hexdigest(),
                    "sent_at": sent_at.isoformat(),
                    "rows": rows}
        path = private / "digest-synthetic-multi.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        path.chmod(0o600)
        def encoded(value):
            return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")
        message = {"id": gmail_id, "threadId": thread_id,
                   "labelIds": ["SENT"],
                   "internalDate": str(int(sent_at.timestamp() * 1000)),
                   "payload": {"mimeType": "multipart/alternative",
                       "headers": [
                           {"name": "From", "value": "sender@example.invalid"},
                           {"name": "To", "value": "family@example.invalid"},
                           {"name": "Subject", "value": subject},
                           {"name": "Message-ID", "value": rfc_id}],
                       "parts": [
                           {"mimeType": "text/plain", "body": {"data": encoded(form_url)}},
                           {"mimeType": "text/html", "body": {
                               "data": encoded('<a href="' + form_url + '">Respond</a>')}}]}}

        class FakeReader:
            def __init__(self):
                self.message, self.reads, self.fail, self.fail_after = message, 0, False, None
            def users(self): return self
            def messages(self): return self
            def get(self, **kwargs):
                assert kwargs == {"userId": "me", "id": gmail_id, "format": "full"}
                return self
            def execute(self, **kwargs):
                assert kwargs == {"num_retries": 0}
                self.reads += 1
                if self.fail or self.fail_after is not None and self.reads >= self.fail_after:
                    raise TimeoutError("synthetic Gmail read failure")
                return copy.deepcopy(self.message)

        reader = FakeReader()
        verifier = GmailSentVerifier(reader, sender="sender@example.invalid",
            recipient="family@example.invalid", form_base="https://family.example.invalid")
        providers = {inv.question_id: LocalProvider(journal, inv) for inv in invitations}
        current = [datetime(2030, 11, 20, 10, tzinfo=ZONE)]

        def build(*, token=TOKEN, invitation_rows=None, owner_login=None,
                  sent_verifier=verifier, sportadmin_config=None, provider_for=None):
            return MobileDigestForm(config=config, journal=journal, manifest_path=path,
                manifest_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                token=token, invitations=tuple(invitation_rows or invitations),
                provider_for=provider_for or (lambda inv: providers[inv.question_id]),
                clock=lambda: current[0], owner_login=owner_login,
                sent_verifier=sent_verifier, sportadmin_config=sportadmin_config)

        build.sent_reader = reader
        build.sent_verifier = verifier

        yield build, invitations, journal, providers, path, current


def test_two_answers_have_separate_journals_and_one_save_each(setup):
    build, invitations, journal, providers, _, _ = setup
    form = build()
    status, page = form.page()
    assert status == 200
    assert "Barn A · Träning" in page and "Barn B · Lagkväll" in page
    assert 'name="d_row-a"' in page and 'name="d_row-b"' in page
    assert TOKEN not in page and "/anmalan/" not in page
    fields = {"d_row-a": ["Y"], "d_row-b": ["N"],
              "c_row-b": ["Syntetiskt förhinder"]}
    code, results, body = form.submit(fields)
    assert code == 200 and [r.outcome for r in results] == ["CONFIRMED", "CONFIRMED"]
    assert "Barn A · Träning" in body and "Barn B · Lagkväll" in body
    assert len(list(journal.root.glob("RSVP-*.json"))) == 2
    proof = build.sent_verifier.verify(
        build().manifest_path, build().manifest_sha256, TOKEN)
    for inv, choice in zip(invitations, ("YES", "NO")):
        row = journal.read(inv)
        provider = providers[inv.question_id]
        assert row["phase"] == "COMMITTED"
        assert row["submission_diagnostic"] == "VERIFIED_COMMITTED"
        assert row["submission_intent"]["decision"] == choice
        assert row["digest_binding"]["sent_proof_sha256"] == proof.fingerprint
        assert row["sent_id"] == proof.gmail_id
        assert len(row["history"]) == 1
        assert provider.saves == provider.readbacks == 1
        assert provider.intent_before_save
    code, repeated, _ = form.submit(fields)
    assert code == 200 and [r.outcome for r in repeated] == ["ALREADY_CONFIRMED"] * 2
    assert all(provider.saves == 1 for provider in providers.values())
    status, page = form.page()
    assert status == 200 and "already confirmed" in page
    assert 'name="d_row-a"' not in page and 'name="d_row-b"' not in page


def _mixed(setup, *, uncertain=False):
    build, invitations, journal, providers, path, current = setup
    sport_config = SportConfig("Europe/Stockholm", (
        SportTeam("Exempel SK P14", "child-c", "Barn C", "Barn C Exempel",
                  "sport@example.invalid", ("portal.example.invalid",), "/calling"),))
    personal = "https://portal.example.invalid/calling/11111111-1111-4111-8111-111111111111"
    sport_inv = parse_sport(sport_config, sender="sport@example.invalid",
        subject="Kallelse Exempel SK P14: Träning 2030-11-21 17:00 för Barn C Exempel",
        html=("<p>Plats: Exempelhallen Svara senast: 2030-11-20 12:00 "
              f"<a href='{personal}'>Svara</a></p>"),
        authenticated=True, received_at=datetime(2030, 11, 19, 10, tzinfo=ZONE))

    class Browser:
        def __init__(self):
            self.status, self.saves, self.reads, self.selected = "PENDING", 0, 0, None
            self.uncertain, self.intent_before_save = uncertain, False

        def snapshot(self, invitation):
            assert invitation == sport_inv
            self.reads += 1
            labels = (("Ej svarat", "PENDING"), ("Kommer ej", "NO"), ("Kommer", "YES"))
            return {"final_url": personal, "member_name": "Barn C Exempel", "heading": "Träning",
                    "page_text": "Exempel SK P14 Exempelhallen 2030-11-21 17:00 2030-11-20 12:00",
                    "tabs": [{"label": label, "count": int(self.status == status),
                              "members": ["Barn C Exempel"] if self.status == status else []}
                             for label, status in labels],
                    "controls": {key: self.status == "PENDING" for key in ("yes", "no", "save")}}

        def select(self, invitation, decision, comment):
            assert invitation == sport_inv and decision in {"YES", "NO"}
            self.selected = decision

        def save(self, invitation):
            assert invitation == sport_inv and self.selected
            record = journal.read(sport_inv)
            self.intent_before_save = bool(record["submission_intent"]["decision"] == self.selected
                                           and record["submission_stage"] == "SAVE_ATTEMPTED")
            self.saves += 1
            if self.uncertain:
                raise TimeoutError("synthetic uncertain Save")
            self.status = self.selected

    browser = Browser()
    providers[sport_inv.question_id] = SportAdminProvider(sport_config, browser)
    manifest = json.loads(path.read_text())
    manifest["rows"][1]["provider"] = "SportAdmin"
    manifest["rows"][1]["questions"] = [{"question_id": sport_inv.question_id,
       "identity": sport_inv.identity, "details_sha256": details_sha256(sport_inv)}]
    path.write_text(json.dumps(manifest))
    path.chmod(0o600)
    form = build(invitation_rows=(invitations[0], sport_inv), sportadmin_config=sport_config)
    return form, sport_inv, browser, manifest, providers[invitations[0].question_id], current


def test_mixed_svenskalag_and_sportadmin_form_has_separate_verified_journals(setup):
    form, sport_inv, browser, _, svensk, _ = _mixed(setup)
    code, page = form.page()
    assert code == 200 and "Barn A · Träning" in page and "Barn C · Exempel SK P14" in page
    code, results, _ = form.submit({"d_row-a": ["Y"], "d_row-b": ["N"],
                                    "c_row-b": ["Syntetiskt förhinder"]})
    assert code == 200 and [r.outcome for r in results] == ["CONFIRMED", "CONFIRMED"]
    journal = setup[2]
    assert len(list(journal.root.glob("RSVP-*.json"))) == 2
    for inv, decision in ((setup[1][0], "YES"), (sport_inv, "NO")):
        record = journal.read(inv)
        assert record["phase"] == "COMMITTED"
        assert record["submission_diagnostic"] == "VERIFIED_COMMITTED"
        assert record["submission_intent"]["decision"] == decision
        assert record["digest_binding"]["sent_proof_sha256"]
        assert len(record["history"]) == 1
    assert svensk.saves == svensk.readbacks == 1 and svensk.intent_before_save
    assert browser.saves == 1 and browser.intent_before_save
    code, repeated, _ = form.submit({"d_row-a": ["Y"], "d_row-b": ["N"],
                                      "c_row-b": ["Syntetiskt förhinder"]})
    assert code == 200 and [r.outcome for r in repeated] == ["ALREADY_CONFIRMED"] * 2
    assert svensk.saves == browser.saves == 1


def test_mixed_form_expired_and_tampered_sportadmin_row_stops(setup):
    form, sport_inv, browser, manifest, svensk, current = _mixed(setup)
    current[0] = sport_inv.deadline
    code, results, _ = form.submit({"d_row-b": ["Y"]})
    assert code == 200 and results[1].outcome == "HOLD_NO_SAVE" and browser.saves == 0
    current[0] = datetime(2030, 11, 20, 10, tzinfo=ZONE)
    manifest["rows"][1]["questions"][0]["identity"] = "tampered"
    form.manifest_path.write_text(json.dumps(manifest))
    form.manifest_path.chmod(0o600)
    form.manifest_sha256 = hashlib.sha256(form.manifest_path.read_bytes()).hexdigest()
    code, results, _ = form.submit({"d_row-a": ["Y"], "d_row-b": ["Y"]})
    assert code == 410 and not results and svensk.saves == browser.saves == 0


def test_mixed_form_uncertain_sportadmin_is_no_retry(setup):
    form, sport_inv, browser, _, svensk, _ = _mixed(setup, uncertain=True)
    code, results, _ = form.submit({"d_row-a": ["Y"], "d_row-b": ["Y"]})
    assert code == 200 and [r.outcome for r in results] == ["CONFIRMED", "HOLD_NO_RETRY"]
    record = setup[2].read(sport_inv)
    assert record["phase"] == "UNCERTAIN"
    assert record["submission_diagnostic"] == "HOLD_UNCERTAIN_NO_RETRY"
    assert browser.saves == svensk.saves == 1
    code, results, _ = form.submit({"d_row-b": ["Y"]})
    assert code == 200 and results[1].outcome == "HOLD_NO_RETRY" and browser.saves == 1


def test_sportadmin_yes_uses_same_journal_and_readback(setup):
    form, sport_inv, browser, _, svensk, _ = _mixed(setup)
    code, results, _ = form.submit({"d_row-b": ["Y"]})
    assert code == 200 and results[1].outcome == "CONFIRMED"
    record = setup[2].read(sport_inv)
    assert record["phase"] == "COMMITTED" and record["decision"] == "YES"
    assert record["submission_diagnostic"] == "VERIFIED_COMMITTED"
    assert browser.status == "YES" and browser.saves == 1 and browser.reads >= 3
    assert svensk.saves == 0


@pytest.mark.parametrize("change", ["sender", "child", "link", "deadline", "auth"])
def test_sportadmin_rejects_wrong_or_manipulated_invitation(setup, change):
    _, sport_inv, _, _, _, _ = _mixed(setup)
    config = SportConfig("Europe/Stockholm", (
        SportTeam("Exempel SK P14", "child-c", "Barn C", "Barn C Exempel",
                  "sport@example.invalid", ("portal.example.invalid",), "/calling"),))
    args = {"sender": "sport@example.invalid",
            "subject": "Kallelse Exempel SK P14: Träning 2030-11-21 17:00 för Barn C Exempel",
            "html": f"<p>Plats: Exempelhallen Svara senast: 2030-11-20 12:00 <a href='{sport_inv.personal_url}'>Svara</a></p>",
            "authenticated": True,
            "received_at": datetime(2030, 11, 19, 10, tzinfo=ZONE)}
    if change == "sender": args["sender"] = "attacker@example.invalid"
    if change == "child": args["subject"] = args["subject"].replace("Barn C Exempel", "Barn D Exempel")
    if change == "link": args["html"] = args["html"].replace("portal.example.invalid", "evil.example.invalid")
    if change == "deadline": args["html"] = args["html"].replace("2030-11-20 12:00", "2030-11-22 12:00")
    if change == "auth": args["authenticated"] = False
    with pytest.raises(Exception):
        parse_sport(config, **args)


def test_sportadmin_snapshot_and_config_fail_closed(setup, tmp_path):
    _, sport_inv, browser, _, _, _ = _mixed(setup)
    config = SportConfig("Europe/Stockholm", (
        SportTeam("Exempel SK P14", "child-c", "Barn C", "Barn C Exempel",
                  "sport@example.invalid", ("portal.example.invalid",), "/calling"),))
    assert validate_sport(config, sport_inv)
    assert not validate_sport(config, replace(sport_inv, child_id="wrong"))
    proof = browser.snapshot(sport_inv)
    assert read_sport_snapshot(config, sport_inv, **proof).status == "PENDING"
    proof["tabs"][0]["members"].append("Barn C Exempel")
    with pytest.raises(Exception):
        read_sport_snapshot(config, sport_inv, **proof)
    proof = browser.snapshot(sport_inv)
    proof["member_name"] = "Barn D Exempel"
    with pytest.raises(Exception):
        read_sport_snapshot(config, sport_inv, **proof)
    proof = browser.snapshot(sport_inv)
    proof["final_url"] = "https://evil.example.invalid/calling/11111111-1111-4111-8111-111111111111"
    with pytest.raises(Exception):
        read_sport_snapshot(config, sport_inv, **proof)
    path = tmp_path / "sportadmin.json"
    path.write_text(json.dumps({"timezone": "Europe/Stockholm", "sportadmin_teams": [{
      "team_id": "Exempel SK P14", "child_id": "child-c", "child_name": "Barn C",
      "member_name": "Barn C Exempel", "sender": "sport@example.invalid",
      "hosts": ["portal.example.invalid"], "route_prefix": "/calling"}]}))
    assert load_sport_config(path).teams[0].child_id == "child-c"
    path.write_text(path.read_text().replace("portal.example.invalid", "not a host"))
    with pytest.raises(Exception):
        load_sport_config(path)


def test_synthetic_sportadmin_example_is_valid():
    example = Path(__file__).parents[1] / "config/examples/sportadmin.example.json"
    assert load_sport_config(example).teams[0].child_id == "child-c"


def test_wrong_provider_label_and_changed_sportadmin_invitation_block_entire_form(setup):
    form, sport_inv, browser, manifest, svensk, _ = _mixed(setup)
    manifest["rows"][1]["provider"] = "Svenskalag"
    form.manifest_path.write_text(json.dumps(manifest))
    form.manifest_path.chmod(0o600)
    form.manifest_sha256 = hashlib.sha256(form.manifest_path.read_bytes()).hexdigest()
    assert form.submit({"d_row-a": ["Y"], "d_row-b": ["N"],
                        "c_row-b": ["Syntetiskt förhinder"]})[0] == 410
    assert svensk.saves == browser.saves == 0
    manifest["rows"][1]["provider"] = "SportAdmin"
    form.manifest_path.write_text(json.dumps(manifest))
    form.manifest_sha256 = hashlib.sha256(form.manifest_path.read_bytes()).hexdigest()
    form.invitations = (setup[1][0], replace(sport_inv, location="Fel hall"))
    assert form.submit({"d_row-b": ["Y"]})[0] == 410
    assert browser.saves == 0


@pytest.mark.parametrize("fields", [
    {"d_row-a": ["Y"], "evil": ["N"]},
    {"d_row-a": ["Y", "N"]},
    {"d_row-a": "Y"},
])
def test_invalid_form_shape_stops_all_rows(setup, fields):
    build, invitations, journal, providers, _, _ = setup
    code, results, _ = build().submit(fields)
    assert code == 400 and results == ()
    assert all(journal.read(inv) is None for inv in invitations)
    assert all(provider.saves == 0 for provider in providers.values())


def test_wrong_token_or_manipulated_invitation_stops_before_save(setup):
    build, invitations, journal, providers, _, _ = setup
    wrong = build(token="wrong-synthetic-form-token-12345")
    assert wrong.page()[0] == 410 and wrong.submit({"d_row-a": ["Y"]})[0] == 410
    changed = build(invitation_rows=(replace(invitations[0], activity="Annat"), invitations[1]))
    assert changed.page()[0] == 410
    assert all(journal.read(inv) is None for inv in invitations)
    assert all(provider.saves == 0 for provider in providers.values())


def test_manifest_changed_after_form_binding_stops_all_rows(setup):
    build, invitations, journal, providers, path, _ = setup
    form = build()
    path.write_bytes(path.read_bytes() + b" ")
    assert form.page()[0] == 410
    assert form.submit({"d_row-a": ["Y"]})[0] == 410
    assert all(journal.read(inv) is None for inv in invitations)
    assert all(provider.saves == 0 for provider in providers.values())


def test_no_without_reason_is_invalid_for_that_row(setup):
    build, invitations, journal, providers, _, _ = setup
    code, results, _ = build().submit({"d_row-a": ["N"], "d_row-b": ["Y"]})
    assert code == 200 and [r.outcome for r in results] == ["INVALID", "CONFIRMED"]
    assert journal.read(invitations[0]) is None
    assert providers[invitations[0].question_id].saves == 0


def test_deadline_holds_one_row_other_can_commit(setup):
    build, invitations, journal, providers, _, current = setup
    current[0] = datetime(2030, 11, 20, 12, 1, tzinfo=ZONE)
    form = build()
    status, page = form.page()
    assert status == 200 and 'name="d_row-a"' not in page
    assert 'name="d_row-b"' in page
    code, results, _ = form.submit({"d_row-a": ["Y"], "d_row-b": ["Y"]})
    assert code == 200 and [r.outcome for r in results] == ["HOLD_NO_SAVE", "CONFIRMED"]
    assert journal.read(invitations[0]) is None
    assert providers[invitations[0].question_id].saves == 0
    assert providers[invitations[1].question_id].saves == 1


def test_uncertain_row_no_retry_other_row_commits(setup):
    build, invitations, journal, providers, _, _ = setup
    providers[invitations[1].question_id].uncertain = True
    form = build()
    fields = {"d_row-a": ["Y"], "d_row-b": ["N"],
              "c_row-b": ["Syntetiskt förhinder"]}
    code, results, _ = form.submit(fields)
    assert code == 200 and [r.outcome for r in results] == ["CONFIRMED", "HOLD_NO_RETRY"]
    assert journal.read(invitations[0])["phase"] == "COMMITTED"
    assert journal.read(invitations[1])["phase"] == "UNCERTAIN"
    assert providers[invitations[1].question_id].saves == 1
    code, repeated, _ = form.submit(fields)
    assert code == 200 and [r.outcome for r in repeated] == ["ALREADY_CONFIRMED", "HOLD_NO_RETRY"]
    assert providers[invitations[1].question_id].saves == 1


def test_per_row_later_missing_and_conflicting_reply(setup):
    build, invitations, journal, providers, _, _ = setup
    form = build()
    code, results, _ = form.submit({"d_row-a": ["L"]})
    assert code == 200 and [r.outcome for r in results] == ["LATER", "MISSING"]
    assert all(journal.read(inv) is None for inv in invitations)
    form.submit({"d_row-a": ["Y"]})
    code, results, _ = form.submit({"d_row-a": ["N"], "c_row-a": ["Other"]})
    assert code == 200 and results[0].outcome == "HOLD_NO_RETRY"
    assert providers[invitations[0].question_id].saves == 1


def test_result_page_escapes_user_visible_text():
    body = result_page((RowResult("row", "<script>", "Activity", "YES", "CONFIRMED"),))
    assert "&lt;script&gt;" in body and "<script>" not in body


def test_private_wsgi_get_post_and_duplicate_field_stop(setup):
    build, invitations, journal, providers, _, _ = setup
    form = build(owner_login="owner@example.invalid")
    def call(method="GET", *, token=TOKEN, login="owner@example.invalid", data=b""):
        status = []
        headers = []
        env = {"PATH_INFO": "/form/" + token, "REQUEST_METHOD": method,
               "REMOTE_ADDR": "127.0.0.1", "HTTP_TAILSCALE_USER_LOGIN": login,
               "CONTENT_TYPE": "application/x-www-form-urlencoded",
               "CONTENT_LENGTH": str(len(data)), "wsgi.input": io.BytesIO(data)}
        result = b"".join(form(env, lambda s, h: (status.append(s), headers.extend(h))))
        return status[0], dict(headers), result.decode()
    assert call(login="other@example.invalid")[0].startswith("403")
    assert call(token="wrong-synthetic-form-token-123456")[0].startswith("404")
    status, headers, page = call()
    assert status.startswith("200") and "Barn A · Träning" in page
    assert headers["Cache-Control"] == "no-store"
    bad = b"d_row-a=Y&d_row-a=N"
    assert call("POST", data=bad)[0].startswith("400")
    assert all(journal.read(inv) is None for inv in invitations)
    payload = urlencode({"d_row-a": "Y", "d_row-b": "N",
                         "c_row-b": "Syntetiskt förhinder"}).encode()
    status, _, result = call("POST", data=payload)
    assert status.startswith("200") and "Confirmed" in result
    assert all(journal.read(inv)["phase"] == "COMMITTED" for inv in invitations)
    assert all(p.saves == 1 for p in providers.values())


def test_valid_independent_sent_proof_and_missing_reader_stop(setup):
    build, invitations, journal, providers, path, _ = setup
    form = build()
    proof = build.sent_verifier.verify(path, form.manifest_sha256, TOKEN)
    assert proof.gmail_id == "synthetic-gmail-id"
    assert build.sent_reader.reads == 1
    assert build(sent_verifier=None).page()[0] == 410
    assert build(sent_verifier=None).submit({"d_row-a": ["Y"]})[0] == 410
    assert all(journal.read(inv) is None for inv in invitations)
    assert all(provider.saves == 0 for provider in providers.values())


@pytest.mark.parametrize("change", ["label", "id", "thread", "recipient", "subject", "rfc", "time", "link"])
def test_wrong_sent_metadata_or_link_stops_before_journal(setup, change):
    build, invitations, journal, providers, _, _ = setup
    message = build.sent_reader.message
    if change == "label":
        message["labelIds"] = ["INBOX"]
    elif change == "id":
        message["id"] = "other-synthetic-id"
    elif change == "thread":
        message["threadId"] = "other-synthetic-thread"
    elif change == "recipient":
        message["payload"]["headers"][1]["value"] = "other@example.invalid"
    elif change == "subject":
        message["payload"]["headers"][2]["value"] = "Other digest"
    elif change == "rfc":
        message["payload"]["headers"][3]["value"] = "<other@example.invalid>"
    elif change == "time":
        message["internalDate"] = str(int(message["internalDate"]) + 60000)
    elif change == "link":
        message["payload"]["parts"][1]["body"]["data"] = base64.urlsafe_b64encode(
            b'<a href="https://family.example.invalid/form/other-token">Respond</a>'
        ).decode().rstrip("=")
    form = build()
    assert form.page()[0] == 410
    assert form.submit({"d_row-a": ["Y"]})[0] == 410
    assert all(journal.read(inv) is None for inv in invitations)
    assert all(provider.saves == 0 for provider in providers.values())


def test_unavailable_sent_read_or_wrong_digest_stops(setup):
    build, invitations, journal, providers, path, _ = setup
    build.sent_reader.fail = True
    assert build().page()[0] == 410
    build.sent_reader.fail = False
    manifest = json.loads(path.read_text())
    manifest["sent_id"] = "wrong-synthetic-message-id"
    path.write_text(json.dumps(manifest))
    assert build().page()[0] == 410
    assert all(journal.read(inv) is None for inv in invitations)
    assert all(provider.saves == 0 for provider in providers.values())


def test_sent_read_lost_after_decision_before_intent_stops_save(setup):
    build, invitations, journal, providers, _, _ = setup
    build.sent_reader.fail_after = 4
    code, results, _ = build().submit({"d_row-a": ["Y"]})
    assert code == 200 and results[0].outcome == "HOLD_NO_SAVE"
    record = journal.read(invitations[0])
    assert record["phase"] == "AUTHORIZED_DECISION"
    assert "submission_intent" not in record
    assert providers[invitations[0].question_id].saves == 0
