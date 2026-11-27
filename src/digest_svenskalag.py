"""Small SENT Digest to Svenskalag first-answer bridge.

The caller must supply a private, already verified SENT manifest and a form
token bound to its exact SHA-256. This module never sends mail or opens a URL.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from family_rsvp import Hold, Invitation, Journal, record_decision, submit
from svenskalag_adapter import Config, validate_invitation
from sportadmin_adapter import Config as SportAdminConfig, validate_invitation as validate_sportadmin


def _adapter(config, invitation):
    if isinstance(config, SportAdminConfig):
        return "SportAdmin", validate_sportadmin(config, invitation)
    if isinstance(config, Config):
        return "Svenskalag", validate_invitation(config, invitation)
    raise Hold("PROVIDER_CONFIG_UNVERIFIED")


@dataclass(frozen=True, repr=False)
class FormAnswer:
    manifest_sha256: str
    token: str
    row_ref: str
    question_id: str
    child_id: str
    activity: str
    decision: str
    comment: str = ""

    def __repr__(self):
        return "<FormAnswer: private values redacted>"


def details_sha256(invitation: Invitation) -> str:
    """Bind the whole personal invitation, including deadline and source URL hash."""
    details = {"question_id": invitation.question_id,
               "identity": invitation.identity, "child_id": invitation.child_id,
               "child_name": invitation.child_name, "team_id": invitation.team_id,
               "activity": invitation.activity, "starts_at": invitation.starts_at.isoformat(),
               "location": invitation.location, "deadline": invitation.deadline.isoformat()}
    return hashlib.sha256(json.dumps(details, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode()).hexdigest()


def _sent_binding(manifest_path: Path, invitation: Invitation,
                  answer: FormAnswer, now: datetime, *, provider_name: str = "Svenskalag") -> dict:
    path = Path(manifest_path)
    if (path.suffix != ".json" or not path.name.startswith("digest-")
            or path.is_symlink() or not path.is_file()
            or path.stat().st_mode & 0o077 or path.parent.is_symlink()
            or path.parent.stat().st_mode & 0o077):
        raise Hold("DIGEST_MANIFEST_UNVERIFIED")
    try:
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        manifest = json.loads(raw)
        sent = datetime.fromisoformat(manifest["sent_at"])
        rows = manifest["rows"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Hold("DIGEST_MANIFEST_UNVERIFIED") from None
    if (not isinstance(answer.manifest_sha256, str) or digest != answer.manifest_sha256
            or not isinstance(answer.token, str) or len(answer.token) < 24
            or not isinstance(rows, list) or not rows
            or not isinstance(now, datetime) or now.tzinfo is None
            or sent.tzinfo is None or not sent <= now < sent + timedelta(hours=25)
            or manifest.get("schema") != 1 or manifest.get("phase") != "SENT"
            or manifest.get("kind") != "FAMILY_DIGEST_RESPONSE"
            or not isinstance(manifest.get("sent_id"), str) or not manifest["sent_id"]
            or not isinstance(manifest.get("recipient"), str) or not manifest["recipient"]
            or not isinstance(manifest.get("mime_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", manifest["mime_sha256"])
            or manifest.get("digest_id") != "D-" + manifest["mime_sha256"]
            or answer.question_id != invitation.question_id
            or answer.child_id != invitation.child_id
            or answer.activity != invitation.activity):
        raise Hold("DIGEST_BINDING_UNVERIFIED")
    refs = [row.get("ref") for row in rows if isinstance(row, dict)]
    if (len(refs) != len(rows) or any(not isinstance(ref, str) or not ref
                                     for ref in refs) or len(set(refs)) != len(refs)
            or any(not isinstance(row.get("questions"), list) for row in rows)):
        raise Hold("DIGEST_ROWS_AMBIGUOUS")
    matches = [row for row in rows if row["ref"] == answer.row_ref]
    if len(matches) != 1:
        raise Hold("DIGEST_ROW_UNVERIFIED")
    row = matches[0]
    if (row.get("section") != "RESPONSE" or row.get("provider") != provider_name
            or row.get("provider_status") != "PENDING"
            or not isinstance(row.get("questions"), list) or len(row["questions"]) != 1
            or row["questions"][0] != {"question_id": invitation.question_id,
                                        "identity": invitation.identity,
                                        "details_sha256": details_sha256(invitation)}
            or row.get("form_token_sha256") !=
                hashlib.sha256(answer.token.encode()).hexdigest()):
        raise Hold("DIGEST_ROW_UNVERIFIED")
    occurrences = [q for candidate in rows if isinstance(candidate, dict)
                   for q in candidate.get("questions", [])
                   if isinstance(q, dict) and q.get("question_id") == invitation.question_id]
    if len(occurrences) != 1:
        raise Hold("DIGEST_OCCURRENCE_DUPLICATE")
    return {"manifest_sha256": digest, "digest_id": manifest["digest_id"],
            "sent_id": manifest["sent_id"], "row_ref": answer.row_ref,
            "question_id": invitation.question_id,
            "details_sha256": details_sha256(invitation),
            "form_token_sha256": hashlib.sha256(answer.token.encode()).hexdigest(),
            "answer_payload_sha256": hashlib.sha256(
                (answer.row_ref + "|" + answer.decision + "|" + answer.comment).encode()).hexdigest()}


def submit_digest_answer(config: Config | SportAdminConfig, journal: Journal, invitation: Invitation,
                         manifest_path: Path, answer: FormAnswer, provider, *,
                         now: datetime, execute: bool = False,
                         sent_check=None) -> str:
    """Record one Digest-bound choice, then invoke the existing one-Save path."""
    provider_name, valid = _adapter(config, invitation)
    if not valid:
        raise Hold("INVITATION_IDENTITY_BLOCKED")
    if answer.decision not in {"YES", "NO"} or not isinstance(answer.comment, str):
        raise Hold("DECISION_INVALID")
    if now.tzinfo is None or now >= min(invitation.deadline, invitation.starts_at):
        raise Hold("INVITATION_EXPIRED_OR_CLOCK_INVALID")
    expected = _sent_binding(manifest_path, invitation, answer, now, provider_name=provider_name)
    sent_proof = sent_check() if sent_check is not None else None
    if sent_proof is not None:
        if (sent_proof.manifest_sha256 != expected["manifest_sha256"]
                or sent_proof.gmail_id != expected["sent_id"]):
            raise Hold("GMAIL_SENT_BINDING_UNVERIFIED")
        expected["sent_proof_sha256"] = sent_proof.fingerprint
    answer_id = "form-" + hashlib.sha256(
        (answer.token + "\0" + answer.row_ref).encode()).hexdigest()
    record_decision(journal, invitation, answer.decision,
                    sent_id=expected["sent_id"], answer_id=answer_id,
                    comment=answer.comment, digest_binding=expected)

    def authorize(record):
        fresh = _sent_binding(manifest_path, invitation, answer, now, provider_name=provider_name)
        if sent_check is not None:
            current_proof = sent_check()
            if current_proof != sent_proof:
                raise Hold("GMAIL_SENT_BINDING_CHANGED")
            fresh["sent_proof_sha256"] = current_proof.fingerprint
        if (fresh != expected or record.get("digest_binding") != expected
                or record.get("sent_id") != expected["sent_id"]
                or record.get("answer_id") != answer_id
                or record.get("decision") != answer.decision
                or record.get("comment") != answer.comment):
            raise Hold("DIGEST_BINDING_CHANGED")

    return submit(journal, invitation, provider, now=now,
                  validate_invitation=lambda inv: _adapter(config, inv) == (provider_name, True),
                  execute=execute, authorize=authorize)
