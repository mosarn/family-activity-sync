"""Offline Children-domain candidate identity decisions.

This module is deliberately independent of Google collection.  Candidate facts are
supplied by source adapters and are usable only when explicitly marked valid.
Objects containing source identifiers have opaque reprs and no serialization API.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Sequence


class DecisionType(str, Enum):
    SAME_OCCURRENCE_STRONG = "SAME_OCCURRENCE_STRONG"
    POSSIBLE_MATCH = "POSSIBLE_MATCH"
    NEW_CANDIDATE = "NEW_CANDIDATE"
    SOURCE_CONFLICT = "SOURCE_CONFLICT"
    INCOMPLETE_SOURCE = "INCOMPLETE_SOURCE"
    IGNORE = "IGNORE"


class ReasonCode(str, Enum):
    SAME_NATIVE_SOURCE_ID = "SAME_NATIVE_SOURCE_ID"
    SAME_ICAL_UID = "SAME_ICAL_UID"
    GMAIL_UID_MATCHES_CALENDAR_ICAL_UID = "GMAIL_UID_MATCHES_CALENDAR_ICAL_UID"
    VALID_DESCRIPTIVE_FACT_EQUAL = "VALID_DESCRIPTIVE_FACT_EQUAL"
    VALID_STRUCTURED_FACT_CONFLICT = "VALID_STRUCTURED_FACT_CONFLICT"
    DESCRIPTIVE_DATA_NOT_IDENTITY = "DESCRIPTIVE_DATA_NOT_IDENTITY"
    NO_SUPPORTED_IDENTITY = "NO_SUPPORTED_IDENTITY"
    SOURCE_READ_PAGINATED = "SOURCE_READ_PAGINATED"
    SOURCE_READ_BOUNDED = "SOURCE_READ_BOUNDED"
    SOURCE_READ_INCOMPLETE = "SOURCE_READ_INCOMPLETE"
    PRESENCE_ONLY_OR_INVALID_FACT = "PRESENCE_ONLY_OR_INVALID_FACT"
    NO_USABLE_ACTIVITY_EVIDENCE = "NO_USABLE_ACTIVITY_EVIDENCE"
    NATIVE_RECURRENCE_EVIDENCE_PRESERVED = "NATIVE_RECURRENCE_EVIDENCE_PRESERVED"
    TRANSPORT_MESSAGE_ID_NOT_ACTIVITY_ID = "TRANSPORT_MESSAGE_ID_NOT_ACTIVITY_ID"


class CandidateKind(str, Enum):
    ACTIVITY_OCCURRENCE = "ACTIVITY_OCCURRENCE"
    UNRESOLVED_ACTIVITY_MESSAGE = "UNRESOLVED_ACTIVITY_MESSAGE"


@dataclass(frozen=True, order=True)
class StructuredFact:
    """A source-shaped semantic value with adapter-supplied validity."""

    name: str
    value: str | None
    valid: bool
    descriptive: bool = False

    @property
    def usable(self) -> bool:
        return self.valid and isinstance(self.value, str) and bool(self.value.strip())


@dataclass(frozen=True, repr=False)
class ActivityCandidate:
    candidate_key: str
    source_type: str
    native_source_id: str | None = None
    source_container_id: str | None = None
    ical_uid: str | None = None
    transport_message_id: str | None = None
    recurrence_id: str | None = None
    recurrence_id_parameters: str | None = None
    recurring_event_id: str | None = None
    original_start: tuple[tuple[str, str], ...] = ()
    facts: tuple[StructuredFact, ...] = ()
    kind: CandidateKind = CandidateKind.ACTIVITY_OCCURRENCE

    def __repr__(self) -> str:
        return "<ActivityCandidate: opaque in-memory identity>"


@dataclass(frozen=True)
class SourceRead:
    source_type: str
    complete: bool
    paginated: bool = False
    bounded: bool = False


@dataclass(frozen=True)
class Decision:
    decision_type: DecisionType
    candidate_key: str | None
    existing_key: str | None
    reason_codes: tuple[ReasonCode, ...]
    evidence_codes: tuple[str, ...] = ()


def _clean(value: str | None) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _native_identity(candidate: ActivityCandidate) -> tuple[str, str, str] | None:
    native_id = _clean(candidate.native_source_id)
    if candidate.source_type == "gmail_ical" or native_id is None:
        return None
    return (candidate.source_type, _clean(candidate.source_container_id) or "", native_id)


def _strong_reasons(left: ActivityCandidate, right: ActivityCandidate) -> set[ReasonCode]:
    reasons: set[ReasonCode] = set()
    if _native_identity(left) is not None and _native_identity(left) == _native_identity(right):
        reasons.add(ReasonCode.SAME_NATIVE_SOURCE_ID)
    left_uid, right_uid = _clean(left.ical_uid), _clean(right.ical_uid)
    if left_uid is not None and left_uid == right_uid:
        types = {left.source_type, right.source_type}
        if types == {"gmail_ical", "google_calendar"}:
            reasons.add(ReasonCode.GMAIL_UID_MATCHES_CALENDAR_ICAL_UID)
        else:
            reasons.add(ReasonCode.SAME_ICAL_UID)
    return reasons


def strong_identity_reasons(left: ActivityCandidate,
                            right: ActivityCandidate) -> tuple[ReasonCode, ...]:
    """Public, value-free evidence that two candidates are strongly identified."""
    return tuple(sorted(_strong_reasons(left, right), key=lambda item: item.value))


def _fact_map(candidate: ActivityCandidate) -> dict[str, str]:
    # Duplicate usable names are ambiguous and therefore excluded.
    grouped: dict[str, list[str]] = {}
    for fact in candidate.facts:
        if fact.usable:
            grouped.setdefault(fact.name, []).append(fact.value.strip())  # type: ignore[union-attr]
    return {name: values[0] for name, values in grouped.items() if len(values) == 1}


def _comparison(left: ActivityCandidate, right: ActivityCandidate) -> tuple[list[str], list[str]]:
    left_facts, right_facts = _fact_map(left), _fact_map(right)
    shared = sorted(left_facts.keys() & right_facts.keys())
    equal = [name for name in shared if left_facts[name] == right_facts[name]]
    conflict = [name for name in shared if left_facts[name] != right_facts[name]]
    return equal, conflict


def _recurrence_evidence(candidate: ActivityCandidate) -> list[str]:
    codes = []
    for name, present in (
        ("RECURRENCE_ID", _clean(candidate.recurrence_id) is not None),
        ("RECURRENCE_ID_PARAMETERS", _clean(candidate.recurrence_id_parameters) is not None),
        ("RECURRING_EVENT_ID", _clean(candidate.recurring_event_id) is not None),
        ("ORIGINAL_START", bool(candidate.original_start)),
    ):
        if present:
            codes.append(name)
    return codes


def decide_candidates(
    incoming: Sequence[ActivityCandidate],
    existing: Sequence[ActivityCandidate] = (),
    source_reads: Sequence[SourceRead] = (),
) -> tuple[Decision, ...]:
    """Return deterministic decisions; absence never creates a decision."""

    decisions: list[Decision] = []
    for read in sorted(source_reads, key=lambda item: (item.source_type, item.complete,
                                                        item.paginated, item.bounded)):
        if read.complete and not read.paginated and not read.bounded:
            continue
        reasons = {ReasonCode.SOURCE_READ_INCOMPLETE}
        if read.paginated:
            reasons.add(ReasonCode.SOURCE_READ_PAGINATED)
        if read.bounded:
            reasons.add(ReasonCode.SOURCE_READ_BOUNDED)
        decisions.append(Decision(DecisionType.INCOMPLETE_SOURCE, None, None,
                                  tuple(sorted(reasons, key=lambda item: item.value)),
                                  (read.source_type,)))

    ordered_existing = sorted(existing, key=lambda item: item.candidate_key)
    for candidate in sorted(incoming, key=lambda item: item.candidate_key):
        recurrence = _recurrence_evidence(candidate)
        strong_matches = []
        possible_matches = []
        for prior in ordered_existing:
            strong = _strong_reasons(candidate, prior)
            equal, conflicts = _comparison(candidate, prior)
            if strong:
                strong_matches.append((prior, strong, equal, conflicts))
            elif equal:
                possible_matches.append((prior, equal))

        if strong_matches:
            prior, strong, equal, conflicts = strong_matches[0]
            reasons = set(strong)
            evidence = [f"EQUAL:{name}" for name in equal]
            if recurrence:
                reasons.add(ReasonCode.NATIVE_RECURRENCE_EVIDENCE_PRESERVED)
                evidence.extend(recurrence)
            if conflicts or len(strong_matches) > 1:
                reasons.add(ReasonCode.VALID_STRUCTURED_FACT_CONFLICT)
                evidence.extend(f"CONFLICT:{name}" for name in conflicts)
                decisions.append(Decision(DecisionType.SOURCE_CONFLICT,
                                          candidate.candidate_key, prior.candidate_key,
                                          tuple(sorted(reasons, key=lambda item: item.value)),
                                          tuple(sorted(evidence))))
            else:
                decisions.append(Decision(DecisionType.SAME_OCCURRENCE_STRONG,
                                          candidate.candidate_key, prior.candidate_key,
                                          tuple(sorted(reasons, key=lambda item: item.value)),
                                          tuple(sorted(evidence))))
        elif possible_matches:
            prior, equal = possible_matches[0]
            decisions.append(Decision(
                DecisionType.POSSIBLE_MATCH, candidate.candidate_key, prior.candidate_key,
                (ReasonCode.DESCRIPTIVE_DATA_NOT_IDENTITY,
                 ReasonCode.VALID_DESCRIPTIVE_FACT_EQUAL),
                tuple(f"EQUAL:{name}" for name in equal)))
        else:
            invalid = any(not fact.usable for fact in candidate.facts)
            has_identity = _native_identity(candidate) is not None or _clean(candidate.ical_uid) is not None
            has_fact = bool(_fact_map(candidate))
            reasons: set[ReasonCode] = set()
            if invalid:
                reasons.add(ReasonCode.PRESENCE_ONLY_OR_INVALID_FACT)
            if candidate.source_type == "gmail_ical" and _clean(candidate.transport_message_id) and not has_identity:
                reasons.add(ReasonCode.TRANSPORT_MESSAGE_ID_NOT_ACTIVITY_ID)
            if has_identity or has_fact or candidate.kind is CandidateKind.UNRESOLVED_ACTIVITY_MESSAGE:
                reasons.add(ReasonCode.NO_SUPPORTED_IDENTITY)
                if recurrence:
                    reasons.add(ReasonCode.NATIVE_RECURRENCE_EVIDENCE_PRESERVED)
                decisions.append(Decision(DecisionType.NEW_CANDIDATE, candidate.candidate_key, None,
                                          tuple(sorted(reasons, key=lambda item: item.value)),
                                          tuple(recurrence)))
            else:
                reasons.add(ReasonCode.NO_USABLE_ACTIVITY_EVIDENCE)
                decisions.append(Decision(DecisionType.IGNORE, candidate.candidate_key, None,
                                          tuple(sorted(reasons, key=lambda item: item.value))))
    return tuple(decisions)
