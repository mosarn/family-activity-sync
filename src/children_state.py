"""Minimal, offline, in-memory state contract for Children occurrences.

The contract deliberately has no persistence or general serialization API.  Its
private values are retained only so the existing identity and semantics modules
can make deterministic decisions across observations.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from children_identity import ActivityCandidate, SourceRead, strong_identity_reasons
from children_semantics import (SemanticDecisionType, SemanticOccurrence, SemanticValue,
                                ValueState, compare_semantics)


class StateDecisionType(str, Enum):
    NEW_ACTIVITY_CANDIDATE = "NEW_ACTIVITY_CANDIDATE"
    NO_CHANGE = "NO_CHANGE"
    ACTIVITY_CHANGED = "ACTIVITY_CHANGED"
    SOURCE_CONFLICT = "SOURCE_CONFLICT"
    INCOMPLETE_SOURCE = "INCOMPLETE_SOURCE"
    INSUFFICIENT_IDENTITY = "INSUFFICIENT_IDENTITY"


class StateReasonCode(str, Enum):
    NO_PRIOR_STATE = "NO_PRIOR_STATE"
    STRONG_IDENTITY = "STRONG_IDENTITY"
    STRONG_IDENTITY_CONFLICT = "STRONG_IDENTITY_CONFLICT"
    SEMANTICALLY_EQUAL = "SEMANTICALLY_EQUAL"
    MEANINGFUL_SEMANTIC_CHANGE = "MEANINGFUL_SEMANTIC_CHANGE"
    RECURRENCE_ID_CONFLICT = "RECURRENCE_ID_CONFLICT"
    OBSERVATION_INCOMPLETE = "OBSERVATION_INCOMPLETE"
    SOURCE_READ_INCOMPLETE = "SOURCE_READ_INCOMPLETE"
    CURRENT_OBSERVATION_MISSING = "CURRENT_OBSERVATION_MISSING"
    STRONG_IDENTITY_NOT_PROVEN = "STRONG_IDENTITY_NOT_PROVEN"


@dataclass(frozen=True, repr=False)
class OccurrenceState:
    """Previously accepted identity, provenance, and meaningful semantics only."""

    source_type: str
    native_source_id: str | None
    source_container_id: str | None
    ical_uid: str | None
    start: SemanticValue
    end: SemanticValue
    status: SemanticValue
    recurrence_id: SemanticValue

    def __repr__(self) -> str:
        return "<OccurrenceState: opaque in-memory state>"


@dataclass(frozen=True, repr=False)
class StateDecision:
    decision_type: StateDecisionType
    reason_codes: tuple[StateReasonCode, ...]

    def __repr__(self) -> str:
        return "<StateDecision: use explicit reason codes>"


def _clean(value: str | None) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _identified(candidate: ActivityCandidate) -> bool:
    native = (candidate.source_type != "gmail_ical"
              and _clean(candidate.native_source_id) is not None)
    return native or _clean(candidate.ical_uid) is not None


def occurrence_state(occurrence: SemanticOccurrence) -> OccurrenceState:
    """Take an immutable snapshot; rejected input errors never include values."""
    if not isinstance(occurrence, SemanticOccurrence):
        raise TypeError("occurrence must be a SemanticOccurrence")
    candidate = occurrence.candidate
    if not _identified(candidate):
        raise ValueError("occurrence has no supported stable identity")
    return OccurrenceState(
        source_type=candidate.source_type,
        native_source_id=_clean(candidate.native_source_id),
        source_container_id=_clean(candidate.source_container_id),
        ical_uid=_clean(candidate.ical_uid),
        start=occurrence.start,
        end=occurrence.end,
        status=occurrence.status,
        recurrence_id=occurrence.recurrence_id,
    )


def _state_occurrence(state: OccurrenceState) -> SemanticOccurrence:
    candidate = ActivityCandidate(
        candidate_key="prior-state", source_type=state.source_type,
        native_source_id=state.native_source_id,
        source_container_id=state.source_container_id, ical_uid=state.ical_uid)
    return SemanticOccurrence(candidate=candidate, start=state.start, end=state.end,
                              status=state.status, recurrence_id=state.recurrence_id)


def _identity_conflict(prior: OccurrenceState, current: ActivityCandidate) -> bool:
    current_native = _clean(current.native_source_id)
    if (prior.source_type == current.source_type and prior.source_type != "gmail_ical"
            and prior.native_source_id is not None and current_native is not None):
        if (prior.source_container_id or "") != (_clean(current.source_container_id) or ""):
            return True
        if prior.native_source_id != current_native:
            return True
    current_uid = _clean(current.ical_uid)
    return (prior.ical_uid is not None and current_uid is not None
            and prior.ical_uid != current_uid)


def _decision(kind: StateDecisionType, *reasons: StateReasonCode) -> StateDecision:
    return StateDecision(kind, tuple(sorted(set(reasons), key=lambda item: item.value)))


def compare_with_state(
    current: SemanticOccurrence | None,
    prior: OccurrenceState | None,
    source_read: SourceRead | None = None,
) -> StateDecision | None:
    """Compare one current observation to accepted state; absence is never deletion."""
    if source_read is not None and not isinstance(source_read, SourceRead):
        raise TypeError("source_read must be a SourceRead")
    read_incomplete = source_read is not None and (
        not source_read.complete or source_read.paginated or source_read.bounded)
    if current is None:
        if read_incomplete:
            return _decision(StateDecisionType.INCOMPLETE_SOURCE,
                             StateReasonCode.CURRENT_OBSERVATION_MISSING,
                             StateReasonCode.SOURCE_READ_INCOMPLETE)
        return None
    if not isinstance(current, SemanticOccurrence):
        raise TypeError("current must be a SemanticOccurrence or None")
    if prior is None:
        if not _identified(current.candidate):
            return _decision(StateDecisionType.INCOMPLETE_SOURCE,
                             StateReasonCode.OBSERVATION_INCOMPLETE)
        return _decision(StateDecisionType.NEW_ACTIVITY_CANDIDATE,
                         StateReasonCode.NO_PRIOR_STATE)
    if not isinstance(prior, OccurrenceState):
        raise TypeError("prior must be an OccurrenceState or None")
    previous = _state_occurrence(prior)
    if _identity_conflict(prior, current.candidate):
        return _decision(StateDecisionType.SOURCE_CONFLICT,
                         StateReasonCode.STRONG_IDENTITY_CONFLICT)
    if not strong_identity_reasons(previous.candidate, current.candidate):
        return _decision(StateDecisionType.INSUFFICIENT_IDENTITY,
                         StateReasonCode.STRONG_IDENTITY_NOT_PROVEN)
    semantic = compare_semantics(previous, current)
    if semantic.decision_type is SemanticDecisionType.NO_CHANGE:
        return _decision(StateDecisionType.NO_CHANGE, StateReasonCode.STRONG_IDENTITY,
                         StateReasonCode.SEMANTICALLY_EQUAL)
    if semantic.decision_type is SemanticDecisionType.ACTIVITY_CHANGED:
        return _decision(StateDecisionType.ACTIVITY_CHANGED,
                         StateReasonCode.STRONG_IDENTITY,
                         StateReasonCode.MEANINGFUL_SEMANTIC_CHANGE)
    if semantic.decision_type is SemanticDecisionType.SOURCE_CONFLICT:
        return _decision(StateDecisionType.SOURCE_CONFLICT,
                         StateReasonCode.STRONG_IDENTITY,
                         StateReasonCode.RECURRENCE_ID_CONFLICT)
    return _decision(StateDecisionType.INCOMPLETE_SOURCE,
                     StateReasonCode.OBSERVATION_INCOMPLETE,
                     StateReasonCode.STRONG_IDENTITY)
