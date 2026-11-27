"""Loopback-published, synthetic-only Compose demo. Never talks to providers."""
from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import os
import re
import socket
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from wsgiref.simple_server import WSGIRequestHandler, make_server
from zoneinfo import ZoneInfo

from digest_svenskalag import details_sha256
from family_rsvp import Hold, Invitation, Journal, Observation, question_id
from gmail_sent import GmailSentVerifier
from mobile_digest import MobileDigestForm
from sportadmin_adapter import load_config as load_sportadmin, validate_invitation as valid_sportadmin
from svenskalag_adapter import load_config as load_svenskalag, validate_invitation as valid_svenskalag
from private_access import OwnerGate, load_owner


def install_demo_egress_guard() -> None:
    """Deny all non-loopback outbound TCP from this demo process."""
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def allowed(address) -> bool:
        return (isinstance(address, tuple) and len(address) >= 2 and
                address[0] in {"127.0.0.1", "::1"})

    def guarded_connect(sock, address):
        if not allowed(address):
            raise OSError("synthetic demo outbound network disabled")
        return original_connect(sock, address)

    def guarded_connect_ex(sock, address):
        if not allowed(address):
            return 13
        return original_connect_ex(sock, address)

    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex


def _private_dir(path: Path) -> None:
    if not path.is_dir() or path.is_symlink() or path.stat().st_mode & 0o077:
        raise Hold("DEMO_PRIVATE_DIR_REQUIRED")


def _read_private(path: Path) -> bytes:
    if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
        raise Hold("DEMO_PRIVATE_FILE_REQUIRED")
    return path.read_bytes()


def _write_new(path: Path, value: dict) -> None:
    if path.exists() or path.is_symlink():
        raise Hold("DEMO_STATE_ALREADY_EXISTS")
    data = (json.dumps(value, sort_keys=True, ensure_ascii=False) + "\n").encode()
    fd, temporary = tempfile.mkstemp(prefix=".demo-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _load_demo_config(root: Path) -> dict:
    try:
        value = json.loads(_read_private(root / "demo.json"))
        if not isinstance(value, dict) or set(value) != {
            "mode", "timezone", "sender", "recipient", "form_base", "token"
        } or value["mode"] != "demo":
            raise ValueError
        ZoneInfo(value["timezone"])
        for key in ("sender", "recipient"):
            address = value[key]
            if (not isinstance(address, str) or
                    not re.fullmatch(r"[^@\s]+@[^@\s]+", address) or
                    address.split("@", 1)[1] != "example.invalid"):
                raise ValueError
        base = urlsplit(value["form_base"])
        if (base.scheme != "https" or not base.hostname or
                not base.hostname.endswith(".example.invalid") or base.port is not None or
                base.username or base.password or base.path or base.query or base.fragment):
            raise ValueError
        if not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", value["token"]):
            raise ValueError
        return value
    except (OSError, ValueError, KeyError, TypeError):
        raise Hold("DEMO_CONFIG_INVALID") from None


def _invitation(team, *, provider: str, starts: datetime, deadline: datetime) -> Invitation:
    if provider == "Svenskalag":
        url = "https://" + team.hosts[0] + "/anmalan/syntheticdemo123"
        identity = hashlib.sha256(url.encode()).hexdigest()
        activity, location = "Träning", "Exempelhallen"
    else:
        identity = "11111111-1111-4111-8111-111111111111"
        url = "https://" + team.hosts[0] + team.route_prefix + "/" + identity
        activity, location = team.team_id + ": Träning", "Exempelsalen"
    return Invitation(team.child_id, team.child_name, team.team_id, activity,
                      starts, location, deadline, url, identity,
                      question_id(team.child_id, identity, provider))


def _manifest(config: dict, invitations: tuple[Invitation, Invitation], sent: datetime) -> dict:
    mime = hashlib.sha256(b"synthetic Compose demo Digest").hexdigest()
    token_sha = hashlib.sha256(config["token"].encode()).hexdigest()
    rows = []
    for ref, provider, invitation in zip(("svenskalag", "sportadmin"),
                                         ("Svenskalag", "SportAdmin"), invitations):
        rows.append({"ref": ref, "section": "RESPONSE", "provider": provider,
                     "provider_status": "PENDING", "form_token_sha256": token_sha,
                     "questions": [{"question_id": invitation.question_id,
                                    "identity": invitation.identity,
                                    "details_sha256": details_sha256(invitation)}]})
    return {"schema": 1, "kind": "FAMILY_DIGEST_RESPONSE", "phase": "SENT",
            "digest_id": "D-" + mime, "mime_sha256": mime,
            "sent_id": "synthetic-compose-sent-001", "gmail_id": "synthetic-compose-sent-001",
            "thread_id": "synthetic-compose-thread-001",
            "rfc_message_id": "<synthetic-compose@example.invalid>",
            "sender": config["sender"], "recipient": config["recipient"],
            "subject": "Synthetic Family Digest", "form_token_sha256": token_sha,
            "sent_at": sent.isoformat(), "rows": rows}


class SyntheticSentReader:
    """Gmail-shaped in-memory readback; no HTTP client or credentials."""
    def __init__(self, manifest: dict, form_url: str):
        self.manifest, self.form_url = manifest, form_url

    def users(self): return self
    def messages(self): return self

    def get(self, **kwargs):
        if kwargs != {"userId": "me", "id": self.manifest["gmail_id"], "format": "full"}:
            raise Hold("DEMO_SENT_ID_MISMATCH")
        return self

    def execute(self, **kwargs):
        if kwargs != {"num_retries": 0}:
            raise Hold("DEMO_GMAIL_RETRY_BLOCKED")
        m = self.manifest
        encoded = lambda value: base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")
        return {"id": m["gmail_id"], "threadId": m["thread_id"],
                "labelIds": ["SENT"],
                "internalDate": str(int(datetime.fromisoformat(m["sent_at"]).timestamp() * 1000)),
                "payload": {"mimeType": "multipart/alternative",
                            "headers": [{"name": name, "value": m[key]} for name, key in
                                (("From", "sender"), ("To", "recipient"),
                                 ("Subject", "subject"), ("Message-ID", "rfc_message_id"))],
                            "parts": [
                                {"mimeType": "text/plain", "body": {"data": encoded(self.form_url)}},
                                {"mimeType": "text/html", "body": {"data": encoded(
                                    '<a href="' + self.form_url + '">Svara</a>')}}]}}


class SyntheticProvider:
    """In-memory provider; only the existing private journal is persistent."""
    def __init__(self, journal: Journal, invitation: Invitation, final_url: str):
        self.journal, self.invitation, self.final_url = journal, invitation, final_url
        record = journal.read(invitation)
        self.status = (record["decision"] if isinstance(record, dict) and
                       record.get("phase") == "COMMITTED" and
                       record.get("submission_diagnostic") == "VERIFIED_COMMITTED"
                       else "PENDING")
        self.saves = 0

    def inspect(self, invitation):
        if invitation != self.invitation:
            raise Hold("DEMO_INVITATION_MISMATCH")
        return Observation(self.status, "synthetic-" + invitation.child_id,
                           self.final_url, self.status == "PENDING")

    def save(self, invitation, decision, before, *, comment, checkpoint):
        if invitation != self.invitation or decision not in {"YES", "NO"}:
            raise Hold("DEMO_SAVE_MISMATCH")
        record = self.journal.read(invitation)
        if (not isinstance(record, dict) or record.get("phase") != "DISPATCH_RESERVED"
                or record.get("submission_intent", {}).get("decision") != decision
                or self.saves or self.status != "PENDING"):
            raise Hold("DEMO_INTENT_REQUIRED")
        checkpoint("SAVE_ATTEMPTED")
        self.saves += 1
        self.status = decision
        checkpoint("SAVE_RETURNED")

    def readback(self, invitation):
        return self.inspect(invitation)


class DemoApplication:
    def __init__(self, config_root: Path, journal_root: Path, *, clock=None,
                 owner_login="demo@example.invalid", private=False):
        self.config_root, self.journal_root = Path(config_root), Path(journal_root)
        _private_dir(self.config_root)
        _private_dir(self.journal_root)
        self.config = _load_demo_config(self.config_root)
        self.svenskalag = load_svenskalag(self.config_root / "svenskalag.json")
        self.sportadmin = load_sportadmin(self.config_root / "sportadmin.json")
        if self.svenskalag.timezone != self.config["timezone"] or self.sportadmin.timezone != self.config["timezone"]:
            raise Hold("DEMO_TIMEZONE_MISMATCH")
        for team in (*self.svenskalag.teams, *self.sportadmin.teams):
            if any(not host.endswith(".example.invalid") for host in team.hosts):
                raise Hold("DEMO_REAL_HOST_BLOCKED")
        self.clock = clock or (lambda: datetime.now(ZoneInfo(self.config["timezone"])))
        self.owner_login, self.private = owner_login, private
        state_path = self.config_root / "demo-state.json"
        manifest_path = self.config_root / "digest-demo.json"
        if not state_path.exists() and not manifest_path.exists():
            now = self.clock()
            state = {"sent_at": now.isoformat(),
                     "starts_at": (now + timedelta(days=3)).replace(hour=17, minute=0, second=0, microsecond=0).isoformat(),
                     "deadline": (now + timedelta(days=2)).replace(hour=12, minute=0, second=0, microsecond=0).isoformat()}
            _write_new(state_path, state)
            invitations = self._invitations(state)
            _write_new(manifest_path, _manifest(self.config, invitations, now))
        state = json.loads(_read_private(state_path))
        self.invitations = self._invitations(state)
        manifest_raw = _read_private(manifest_path)
        manifest = json.loads(manifest_raw)
        if manifest != _manifest(self.config, self.invitations,
                                  datetime.fromisoformat(state["sent_at"])):
            raise Hold("DEMO_MANIFEST_CHANGED")
        self.journal = Journal(self.journal_root)
        self.providers = {}
        for inv in self.invitations:
            self.providers[inv.question_id] = SyntheticProvider(
                self.journal, inv, inv.personal_url)
        form_url = self.config["form_base"] + "/form/" + self.config["token"]
        verifier = GmailSentVerifier(SyntheticSentReader(manifest, form_url),
                                     sender=self.config["sender"],
                                     recipient=self.config["recipient"],
                                     form_base=self.config["form_base"])
        self.form = MobileDigestForm(
            config=self.svenskalag, sportadmin_config=self.sportadmin,
            journal=self.journal, manifest_path=manifest_path,
            manifest_sha256=hashlib.sha256(manifest_raw).hexdigest(),
            token=self.config["token"], invitations=self.invitations,
            provider_for=lambda inv: self.providers[inv.question_id],
            clock=self.clock, owner_login=self.owner_login, sent_verifier=verifier)

    def _invitations(self, state: dict) -> tuple[Invitation, Invitation]:
        try:
            starts = datetime.fromisoformat(state["starts_at"])
            deadline = datetime.fromisoformat(state["deadline"])
            sent = datetime.fromisoformat(state["sent_at"])
            if not sent.tzinfo or not starts.tzinfo or not deadline.tzinfo or not sent < deadline < starts:
                raise ValueError
            if len(self.svenskalag.teams) != 1 or len(self.sportadmin.teams) != 1:
                raise ValueError
            invitations = (_invitation(self.svenskalag.teams[0], provider="Svenskalag",
                                       starts=starts, deadline=deadline),
                           _invitation(self.sportadmin.teams[0], provider="SportAdmin",
                                       starts=starts, deadline=deadline))
            if not valid_svenskalag(self.svenskalag, invitations[0]) or not valid_sportadmin(self.sportadmin, invitations[1]):
                raise ValueError
            return invitations
        except (KeyError, ValueError, TypeError, AttributeError):
            raise Hold("DEMO_STATE_INVALID") from None

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "")
        if path == "/health" and environ.get("REQUEST_METHOD") == "GET":
            body = b"synthetic demo ready\n"
            start_response("200 OK", [("Content-Type", "text/plain"),
                                      ("Content-Length", str(len(body))),
                                      ("Cache-Control", "no-store")])
            return [body]
        if path == "/" and environ.get("REQUEST_METHOD") == "GET":
            link = "/form/" + self.config["token"]
            body = ("<!doctype html><html lang='sv'><meta charset='utf-8'>"
                    "<h1>Family Activity Sync – syntetisk demo</h1>"
                    "<p>Endast lokalt demoläge. Ingen Gmail, Calendar eller förening kontaktas.</p>"
                    f"<a href='{html.escape(link, quote=True)}'>Öppna mobil-OSA</a></html>").encode()
            start_response("200 OK", [("Content-Type", "text/html; charset=utf-8"),
                                      ("Content-Length", str(len(body))),
                                      ("Cache-Control", "no-store")])
            return [body]
        # In private mode OwnerGate has already checked Basic auth and injected
        # trusted identity. The ordinary demo retains its synthetic identity.
        local = dict(environ)
        if not self.private:
            local["REMOTE_ADDR"] = "127.0.0.1"
            local["HTTP_TAILSCALE_USER_LOGIN"] = "demo@example.invalid"
        return self.form(local, start_response)


class QuietHandler(WSGIRequestHandler):
    """Never log personal form paths or headers to Docker stdout."""
    def log_message(self, format, *args):
        pass


def main() -> None:
    if os.environ.get("FAS_MODE") != "demo":
        raise SystemExit("Only synthetic demo mode is available")
    install_demo_egress_guard()
    config_root = Path(os.environ.get("FAS_CONFIG_ROOT", "/app/private/config"))
    journal_root = Path(os.environ.get("FAS_JOURNAL_ROOT", "/app/private/journal"))
    port = int(os.environ.get("FAS_PORT", "8080"))
    access_mode = os.environ.get("FAS_ACCESS_MODE", "demo")
    if access_mode == "private":
        owner = load_owner(config_root / "private-access.json")
        app = OwnerGate(DemoApplication(config_root, journal_root,
                                        owner_login=owner.owner_login, private=True), owner)
    elif access_mode == "demo":
        app = DemoApplication(config_root, journal_root)
    else:
        raise SystemExit("Unsupported access mode")
    with make_server("0.0.0.0", port, app, handler_class=QuietHandler) as server:
        print("synthetic demo listening inside isolated container", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
