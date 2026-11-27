from __future__ import annotations

import json
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from family_rsvp import Hold, Journal, Observation, record_decision, submit
from svenskalag_adapter import BrowserProvider, load_config, parse_invitation, read_snapshot, validate_invitation


CONFIG = Path(__file__).resolve().parents[1] / "config/examples/svenskalag.example.json"
ZONE = ZoneInfo("Europe/Stockholm")
URL = "https://club.example.invalid/anmalan/synthetic123"
FINAL = "https://club.example.invalid/team-a/aktivitet/123/456/789"
SUBJECT = "Kallelse till Träning, tors 21 nov."
HTML = ("<p>Barn A är kallad till: Träning, tor 21 nov kl. 17:00 "
        "(Samling: 16:45) Plats: Exempelhallen Svara senast ons 20 nov "
        "kl. 12:00. Kan du närvara? Svara på: <a href='" + URL +
        "'>Svara</a> Denna kallelse är skickad via Svenskalag.se.</p>")


class FakeProvider:
    def __init__(self, status="PENDING", *, fail=False, mismatch=False):
        self.status, self.fail, self.mismatch = status, fail, mismatch
        self.saves, self.readbacks, self.intent_seen = 0, 0, False
        self.journal = self.invitation = None

    def inspect(self, invitation):
        return Observation(self.status, "synthetic-member", FINAL, self.status == "PENDING")

    def save(self, invitation, decision, before, *, comment, checkpoint):
        self.saves += 1
        row = self.journal.read(self.invitation)
        self.intent_seen = row["submission_intent"]["decision"] == decision and row["submission_stage"] == "BEFORE_SAVE"
        checkpoint("SAVE_ATTEMPTED")
        if self.fail:
            raise TimeoutError("synthetic uncertain save")
        self.status = decision
        checkpoint("SAVE_RETURNED")

    def readback(self, invitation):
        self.readbacks += 1
        return Observation("PENDING" if self.mismatch else self.status,
                           "synthetic-member", FINAL, False)


class SvenskalagTests(unittest.TestCase):
    def setUp(self):
        self.config = load_config(CONFIG)
        self.invitation = parse_invitation(self.config, sender="Exempel IF - P12",
            subject=SUBJECT, html=HTML, authenticated=True,
            received_at=datetime(2030, 11, 19, 10, tzinfo=ZONE))
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "journal"
        self.root.mkdir(mode=0o700)
        self.journal = Journal(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def provider(self, **kwargs):
        p = FakeProvider(**kwargs)
        p.journal, p.invitation = self.journal, self.invitation
        return p

    def decision(self, value, comment=""):
        record_decision(self.journal, self.invitation, value,
                        sent_id="synthetic-sent", answer_id="synthetic-answer", comment=comment)

    def submit(self, provider, execute=True):
        return submit(self.journal, self.invitation, provider,
            now=datetime(2030, 11, 19, 11, tzinfo=ZONE),
            validate_invitation=lambda inv: validate_invitation(self.config, inv),
            execute=execute)

    def test_personal_invitation_and_binding(self):
        self.assertTrue(validate_invitation(self.config, self.invitation))
        self.assertEqual(self.invitation.child_name, "Barn A")
        self.assertEqual(self.invitation.activity, "Träning")
        self.assertEqual(self.invitation.starts_at.hour, 17)
        for changed in (replace(self.invitation, child_id="other"),
                        replace(self.invitation, personal_url=URL + "?x=1"),
                        replace(self.invitation, activity="")):
            self.assertFalse(validate_invitation(self.config, changed))

    def test_untrusted_or_ambiguous_invitation_holds(self):
        for args in ({"authenticated": False}, {"sender": "other"},
                     {"html": HTML.replace("</p>", "<a href='" + URL + "'>again</a></p>")},
                     {"html": HTML.replace("Barn A", "Barn B")},
                     {"html": HTML.replace(URL, "https://evil.example.invalid/anmalan/synthetic123")}):
            base = dict(sender="Exempel IF - P12", subject=SUBJECT, html=HTML,
                        authenticated=True, received_at=datetime(2030, 11, 19, 10, tzinfo=ZONE))
            base.update(args)
            with self.assertRaises(Hold):
                parse_invitation(self.config, **base)

    def test_panel_pending_yes_no_and_ambiguity(self):
        base = {"member_id": "synthetic-member", "status_rows": ["Barn A Kallad"],
                "selected": {"yes": 0, "no": 0},
                "controls": {"yes": 1, "no": 1, "comment": 1, "save": 1},
                "badges": [{"text": "Kallad", "classes": ["sl-badge"]},
                           {"text": "Ej svarat", "classes": ["sl-badge"]}]}
        page = "Barn A Exempel IF P12 Träning Exempelhallen torsdag 21 nov, 17:00"
        def observe(row, **kw):
            return read_snapshot(self.config, self.invitation, final_url=FINAL,
                                 page_text=kw.get("page_text", page), rows=kw.get("rows", [row]))
        self.assertEqual(observe(base).status, "PENDING")
        for answer, css in (("Kommer", "sl-badge-success"), ("Kan ej", "sl-badge-danger")):
            saved = {**base, "controls": {k: 0 for k in base["controls"]},
                     "badges": [base["badges"][0], {"text": answer, "classes": ["sl-badge", css]}]}
            self.assertEqual(observe(saved).status, "YES" if answer == "Kommer" else "NO")
        for kwargs in ({"rows": [base, base]}, {"page_text": page.replace("Exempelhallen", "Annat")},
                       {"rows": [{**base, "status_rows": ["Barn B Kallad"]}]}):
            with self.assertRaises(Hold):
                observe(base, **kwargs)

    def test_yes_end_to_end_and_no_duplicate(self):
        self.decision("YES")
        provider = self.provider()
        self.assertEqual(self.submit(provider, False), "DRY_RUN_READY_YES")
        self.assertEqual(provider.saves, 0)
        self.assertEqual(self.submit(provider), "COMMITTED_YES")
        self.assertTrue(provider.intent_seen)
        self.assertEqual((provider.saves, provider.readbacks), (1, 1))
        row = self.journal.read(self.invitation)
        self.assertEqual((row["phase"], row["submission_diagnostic"]),
                         ("COMMITTED", "VERIFIED_COMMITTED"))
        with self.assertRaises(Hold):
            self.submit(provider)
        self.assertEqual(provider.saves, 1)

    def test_no_end_to_end(self):
        self.decision("NO", "Syntetiskt förhinder")
        provider = self.provider()
        self.assertEqual(self.submit(provider), "COMMITTED_NO")
        self.assertTrue(provider.intent_seen)
        self.assertEqual((provider.saves, provider.readbacks), (1, 1))

    def test_uncertain_save_and_readback_no_retry(self):
        for kwargs in ({"fail": True}, {"mismatch": True}):
            with self.subTest(kwargs=kwargs):
                self.tearDown(); self.setUp()
                self.decision("YES")
                provider = self.provider(**kwargs)
                with self.assertRaisesRegex(Hold, "HOLD_UNCERTAIN_NO_RETRY"):
                    self.submit(provider)
                row = self.journal.read(self.invitation)
                self.assertEqual(row["phase"], "UNCERTAIN")
                self.assertIn("submission_intent", row)
                with self.assertRaises(Hold):
                    self.submit(provider)
                self.assertEqual(provider.saves, 1)

    def test_bad_configuration(self):
        data = json.loads(CONFIG.read_text())
        data["svenskalag_teams"].append(data["svenskalag_teams"][0])
        path = self.root / "bad.json"
        path.write_text(json.dumps(data))
        with self.assertRaises(Hold):
            load_config(path)

    def test_shared_sender_selects_only_exact_personal_child(self):
        data = json.loads(CONFIG.read_text())
        other = {**data["svenskalag_teams"][0], "team_id": "Other IF F12",
                 "child_id": "child-b", "child_name": "Barn B"}
        data["svenskalag_teams"].append(other)
        path = self.root / "shared-sender.json"
        path.write_text(json.dumps(data))
        config = load_config(path)
        chosen = parse_invitation(config, sender="Exempel IF - P12",
            subject=SUBJECT, html=HTML, authenticated=True,
            received_at=datetime(2030, 11, 19, 10, tzinfo=ZONE))
        self.assertEqual((chosen.child_id, chosen.team_id), (self.invitation.child_id,
                         self.invitation.team_id))
        with self.assertRaisesRegex(Hold, "TEAM_UNVERIFIED"):
            parse_invitation(config, sender="Exempel IF - P12", subject=SUBJECT,
                html=HTML.replace("Barn A", "Unknown child"), authenticated=True,
                received_at=datetime(2030, 11, 19, 10, tzinfo=ZONE))
        data["svenskalag_teams"][1]["child_name"] = "Barn A"
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(Hold, "TEAM_UNVERIFIED"):
            parse_invitation(load_config(path), sender="Exempel IF - P12",
                subject=SUBJECT, html=HTML, authenticated=True,
                received_at=datetime(2030, 11, 19, 10, tzinfo=ZONE))

    def test_prefix_free_read_requires_exact_personal_panel(self):
        data = json.loads(CONFIG.read_text())
        del data["svenskalag_teams"][0]["route_prefix"]
        path = self.root / "prefix-free.json"
        path.write_text(json.dumps(data))
        config = load_config(path)
        self.assertIsNone(config.teams[0].route_prefix)
        invitation = parse_invitation(config, sender="Exempel IF - P12",
            subject=SUBJECT, html=HTML, authenticated=True,
            received_at=datetime(2030, 11, 19, 10, tzinfo=ZONE))
        page = "Barn A Exempel IF P12 Träning Exempelhallen torsdag 21 nov, 17:00"
        row = {"member_id": "synthetic-member", "status_rows": ["Barn A Kallad"],
               "selected": {"yes": 0, "no": 0},
               "controls": {"yes": 1, "no": 1, "comment": 1, "save": 1},
               "badges": [{"text": "Kallad", "classes": ["sl-badge"]},
                          {"text": "Ej svarat", "classes": ["sl-badge"]}]}
        def observe(**changes):
            args = dict(final_url="https://club.example.invalid/other/panel",
                        page_text=page, rows=[row], require_route_prefix=False)
            args.update(changes)
            return read_snapshot(config, invitation, **args)
        self.assertEqual(observe().status, "PENDING")
        for changes in ({"page_text": page.replace("Träning", "Match")},
                        {"page_text": page.replace("Barn A", "Barn B")},
                        {"page_text": page.replace("Exempelhallen", "Annan hall")},
                        {"rows": [row, row]},
                        {"rows": [{**row, "status_rows": ["Barn B Kallad"]}]},
                        {"final_url": "https://other.example.invalid/other/panel"}):
            with self.subTest(changes=changes), self.assertRaises(Hold):
                observe(**changes)
        with self.assertRaisesRegex(Hold, "PERSONAL_ROUTE_UNVERIFIED"):
            read_snapshot(config, invitation, final_url=FINAL,
                          page_text=page, rows=[row])
        path.write_text("{")
        with self.assertRaises(Hold):
            load_config(path)

    def test_browser_provider_fresh_contexts_one_save(self):
        state = {"answer": None, "saves": 0, "contexts": 0, "selected": None}

        class Locator:
            def __init__(self, kind="panel"):
                self.kind = kind
            def filter(self, **_):
                return self
            def get_by_text(self, *_args, **_kwargs):
                return self
            def locator(self, selector):
                if "accept" in selector:
                    return Locator("yes")
                if "decline" in selector:
                    return Locator("no")
                if "save-reply" in selector:
                    return Locator("save")
                return Locator("comment")
            def count(self):
                return 1
            def get_attribute(self, _):
                return "synthetic-member"
            def is_enabled(self):
                return True
            def click(self, **_):
                if self.kind == "save":
                    state["saves"] += 1
                    state["answer"] = state["selected"]
                else:
                    state["selected"] = self.kind.upper()

        class Page:
            url = FINAL
            def goto(self, url, **_):
                assert url == URL
            def wait_for_function(self, *_args, **_kwargs):
                return True
            def locator(self, *_args):
                return Locator()
            def evaluate(self, *_args):
                answer = state["answer"]
                badge = {None: "Ej svarat", "YES": "Kommer", "NO": "Kan ej"}[answer]
                css = {None: "sl-badge", "YES": "sl-badge-success", "NO": "sl-badge-danger"}[answer]
                return {"page_text": "Barn A Exempel IF P12 Träning Exempelhallen torsdag 21 nov, 17:00",
                        "rows": [{"member_id": "synthetic-member", "status_rows": ["Barn A Kallad"],
                                  "selected": {"yes": 0, "no": 0},
                                  "controls": {k: int(answer is None) for k in
                                               ("yes", "no", "comment", "save")},
                                  "badges": [{"text": "Kallad", "classes": ["sl-badge"]},
                                             {"text": badge, "classes": ["sl-badge", css]}]}]}

        @contextmanager
        def factory():
            state["contexts"] += 1
            yield Page()

        provider = BrowserProvider(self.config, factory)
        self.decision("YES")
        self.assertEqual(self.submit(provider), "COMMITTED_YES")
        self.assertEqual((state["contexts"], state["saves"]), (3, 1))
        with self.assertRaises(Hold):
            self.submit(provider)
        self.assertEqual(state["saves"], 1)


if __name__ == "__main__":
    unittest.main()
