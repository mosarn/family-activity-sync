"""Provider-neutral, durable first-answer RSVP transaction.

An adapter supplies fresh observations and one Save dispatch. A journal with any
submission intent is never retried automatically, including after a crash.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


class Hold(Exception):
    """Fixed reason only; never put personal links or provider errors in logs."""


@dataclass(frozen=True, repr=False)
class Invitation:
    child_id: str
    child_name: str
    team_id: str
    activity: str
    starts_at: datetime
    location: str
    deadline: datetime
    personal_url: str
    identity: str
    question_id: str

    def __repr__(self):
        return "<Invitation: private values redacted>"


@dataclass(frozen=True)
class Observation:
    status: str
    member_id: str
    final_url: str
    controls: bool


def question_id(child_id: str, identity: str, provider: str = "Svenskalag") -> str:
    if provider not in {"Svenskalag", "SportAdmin"}:
        raise Hold("PROVIDER_UNVERIFIED")
    material = f"{provider}\0{child_id}\0{identity}".encode()
    return "RSVP-" + hashlib.sha256(material).hexdigest().upper()[:32]


def _write(path: Path, record: dict):
    payload = (json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n").encode()
    fd, temporary = tempfile.mkstemp(prefix=".rsvp-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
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


class Journal:
    def __init__(self, root: Path):
        self.root = Path(root)
        if not self.root.is_dir() or self.root.is_symlink() or self.root.stat().st_mode & 0o077:
            raise Hold("PRIVATE_JOURNAL_REQUIRED")

    def _path(self, invitation):
        if not re.fullmatch(r"RSVP-[0-9A-F]{32}", invitation.question_id):
            raise Hold("QUESTION_ID_INVALID")
        path = self.root / (invitation.question_id + ".json")
        if path.is_symlink():
            raise Hold("JOURNAL_LINK_BLOCKED")
        return path

    @contextmanager
    def locked(self):
        path = self.root / ".lock"
        if path.is_symlink():
            raise Hold("JOURNAL_LINK_BLOCKED")
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def read(self, invitation):
        path = self._path(invitation)
        if not path.exists():
            return None
        if path.stat().st_mode & 0o077:
            raise Hold("PRIVATE_JOURNAL_REQUIRED")
        try:
            with path.open("r", encoding="utf-8") as stream:
                return json.load(stream)
        except (OSError, ValueError):
            raise Hold("JOURNAL_UNREADABLE") from None

    def put(self, invitation, record):
        _write(self._path(invitation), record)


def _binding(invitation):
    return {"question_id": invitation.question_id, "identity": invitation.identity,
            "child_id": invitation.child_id, "child_name": invitation.child_name,
            "team_id": invitation.team_id, "activity": invitation.activity,
            "location": invitation.location, "starts_at": invitation.starts_at.isoformat(),
            "deadline": invitation.deadline.isoformat()}


def record_decision(journal: Journal, invitation: Invitation, decision: str,
                    *, sent_id: str, answer_id: str, comment: str = "",
                    digest_binding: dict | None = None):
    """Caller must supply IDs from its own verified sent/answer evidence."""
    if (decision not in {"YES", "NO"} or not isinstance(sent_id, str)
            or not sent_id.strip() or not isinstance(answer_id, str)
            or not answer_id.strip() or not isinstance(comment, str)):
        raise Hold("DECISION_EVIDENCE_REQUIRED")
    if decision == "NO" and not comment.strip():
        raise Hold("DECLINE_REASON_REQUIRED")
    with journal.locked():
        prior = journal.read(invitation)
        if prior is not None and (not isinstance(prior, dict)
                or prior.get("phase") != "REQUEST_SENT"
                or any(prior.get(key) != value for key, value in _binding(invitation).items())
                or prior.get("sent_id") != sent_id):
            raise Hold("PRIOR_DECISION_BLOCKED")
        journal.put(invitation, {**(prior or {}), **_binding(invitation), "phase": "AUTHORIZED_DECISION",
            "sent_id": sent_id, "answer_id": answer_id, "decision": decision,
            "comment": comment, "history": [{"answer_id": answer_id, "decision": decision}],
            "digest_binding": digest_binding})


def submit(journal: Journal, invitation: Invitation, provider, *, now: datetime,
           validate_invitation, execute: bool = False, authorize=None):
    """At most one Save; commit only after independent provider readback."""
    if not validate_invitation(invitation):
        raise Hold("INVITATION_IDENTITY_BLOCKED")
    if (now.tzinfo is None or invitation.deadline.tzinfo is None
            or now >= min(invitation.deadline, invitation.starts_at)):
        raise Hold("INVITATION_EXPIRED_OR_CLOCK_INVALID")
    with journal.locked():
        record = journal.read(invitation)
        if (not isinstance(record, dict) or any(record.get(k) != v for k, v in
                _binding(invitation).items()) or record.get("phase") != "AUTHORIZED_DECISION"
                or record.get("decision") not in {"YES", "NO"}
                or not record.get("sent_id") or not record.get("answer_id")
                or record.get("history") != [{"answer_id": record.get("answer_id"),
                                               "decision": record.get("decision")}]
                or "submission_intent" in record):
            raise Hold("AUTHORIZED_DECISION_REQUIRED_OR_PRIOR_SUBMISSION")
        if record["decision"] == "NO" and not str(record.get("comment", "")).strip():
            raise Hold("DECLINE_REASON_REQUIRED")
        if authorize is not None:
            authorize(record)
        try:
            before = provider.inspect(invitation)
        except Exception:
            raise Hold("PROVIDER_PREFLIGHT_UNCERTAIN") from None
        if before.status != "PENDING" or not before.controls or not before.member_id:
            raise Hold("PROVIDER_PREFLIGHT_UNVERIFIED")
        if not execute:
            return "DRY_RUN_READY_" + record["decision"]
        if authorize is not None:
            authorize(record)
        record["submission_intent"] = {"decision": record["decision"],
            "identity": invitation.identity, "member_id": before.member_id,
            "final_url_sha256": hashlib.sha256(before.final_url.encode()).hexdigest(),
            "reserved_at": now.isoformat()}
        record["phase"] = "DISPATCH_RESERVED"
        record["submission_stage"] = "BEFORE_SAVE"
        journal.put(invitation, record)
        try:
            def checkpoint(stage):
                if stage not in {"BROWSER_READY", "PAGE_LOADED", "PARTICIPANT_VERIFIED",
                        "ANSWER_SELECTED", "COMMENT_ENTERED", "SAVE_ENABLED",
                        "SAVE_ATTEMPTED", "SAVE_RETURNED"}:
                    raise Hold("SUBMISSION_STAGE_INVALID")
                record["submission_stage"] = stage
                journal.put(invitation, record)
            provider.save(invitation, record["decision"], before,
                          comment=record["comment"], checkpoint=checkpoint)
            record["submission_stage"] = "SAVE_RETURNED"
            record["submission_dispatch_returned_at"] = now.isoformat()
            journal.put(invitation, record)
            after = provider.readback(invitation)
            record["submission_readback_status"] = after.status
            journal.put(invitation, record)
            if (after.status != record["decision"] or after.member_id != before.member_id
                    or after.final_url != before.final_url):
                raise Hold("PROVIDER_READBACK_MISMATCH")
            record["phase"] = "COMMITTED"
            record["submission_diagnostic"] = "VERIFIED_COMMITTED"
            record["submission_stage"] = "VERIFIED_COMMITTED"
            journal.put(invitation, record)
            return "COMMITTED_" + record["decision"]
        except Exception:
            record["phase"] = "UNCERTAIN"
            record["submission_diagnostic"] = "HOLD_UNCERTAIN_NO_RETRY"
            try:
                journal.put(invitation, record)
            except Exception:
                pass
            raise Hold("HOLD_UNCERTAIN_NO_RETRY") from None
