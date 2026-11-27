"""Privacy-approved offline occurrence semantics and change decisions.

Only allowlisted, non-descriptive source values enter this model.  It performs no
I/O, persistence, recurrence inference, timezone guessing, or end-time inference.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import Enum
from typing import Any, Mapping, Sequence

from children_identity import ActivityCandidate, strong_identity_reasons


class ValueState(str, Enum):
    VALID = "VALID"
    INVALID = "INVALID"
    AMBIGUOUS = "AMBIGUOUS"
    MISSING = "MISSING"


class SemanticDecisionType(str, Enum):
    NO_CHANGE = "NO_CHANGE"
    ACTIVITY_CHANGED = "ACTIVITY_CHANGED"
    SOURCE_CONFLICT = "SOURCE_CONFLICT"
    INSUFFICIENT_SEMANTIC_DATA = "INSUFFICIENT_SEMANTIC_DATA"


class SemanticReasonCode(str, Enum):
    START_EQUAL = "START_EQUAL"
    START_CHANGED = "START_CHANGED"
    END_EQUAL = "END_EQUAL"
    END_CHANGED = "END_CHANGED"
    STATUS_EQUAL = "STATUS_EQUAL"
    STATUS_CHANGED = "STATUS_CHANGED"
    RECURRENCE_ID_EQUAL = "RECURRENCE_ID_EQUAL"
    RECURRENCE_ID_CONFLICT = "RECURRENCE_ID_CONFLICT"
    SEQUENCE_EQUAL = "SEQUENCE_EQUAL"
    SEQUENCE_CHANGED = "SEQUENCE_CHANGED"
    UPDATED_EQUAL = "UPDATED_EQUAL"
    UPDATED_CHANGED = "UPDATED_CHANGED"
    VALUE_INVALID = "VALUE_INVALID"
    VALUE_AMBIGUOUS = "VALUE_AMBIGUOUS"
    VALUE_MISSING = "VALUE_MISSING"
    DURATION_PRESENT_WITHOUT_END = "DURATION_PRESENT_WITHOUT_END"
    STRONG_IDENTITY_REQUIRED = "STRONG_IDENTITY_REQUIRED"
    SEMANTIC_COMPARISON_NOT_POSSIBLE = "SEMANTIC_COMPARISON_NOT_POSSIBLE"
    ACTIVE_CANCELLED_CONFLICT = "ACTIVE_CANCELLED_CONFLICT"
    VERSION_METADATA_ONLY = "VERSION_METADATA_ONLY"


@dataclass(frozen=True, repr=False)
class SemanticValue:
    state: ValueState
    value: tuple[str, ...] | int | None = None

    def __repr__(self) -> str:
        return "<SemanticValue: opaque>"


MISSING = SemanticValue(ValueState.MISSING)


@dataclass(frozen=True, repr=False)
class SemanticOccurrence:
    candidate: ActivityCandidate
    start: SemanticValue = MISSING
    end: SemanticValue = MISSING
    duration: SemanticValue = MISSING
    status: SemanticValue = MISSING
    recurrence_id: SemanticValue = MISSING
    sequence: SemanticValue = MISSING
    updated: SemanticValue = MISSING
    created: SemanticValue = MISSING
    etag: SemanticValue = MISSING
    method: SemanticValue = MISSING

    def __repr__(self) -> str:
        return "<SemanticOccurrence: opaque privacy-approved facts>"


@dataclass(frozen=True, repr=False)
class SemanticDecision:
    decision_type: SemanticDecisionType
    current_key: str
    previous_key: str
    reason_codes: tuple[SemanticReasonCode, ...]
    evidence_codes: tuple[str, ...] = ()

    def __repr__(self) -> str:
        return "<SemanticDecision: use explicit reason codes>"


_ICAL_DATE = re.compile(r"^[0-9]{8}$")
_ICAL_UTC = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
_ICAL_OFFSET = re.compile(r"^[0-9]{8}T[0-9]{6}[+-][0-9]{4}$")
_DURATION = re.compile(r"^[+-]?P(?=\d|T\d)(?:\d+W|(?:\d+D)?(?:T(?:\d+H)?(?:\d+M)?(?:\d+S)?)?)$")


def _missing_or_invalid(raw: Any) -> SemanticValue | None:
    if raw is None:
        return MISSING
    if not isinstance(raw, str) or not raw.strip():
        return SemanticValue(ValueState.INVALID)
    return None


def _date_value(raw: str) -> SemanticValue:
    try:
        parsed = date.fromisoformat(raw)
    except ValueError:
        return SemanticValue(ValueState.INVALID)
    if parsed.isoformat() != raw:
        return SemanticValue(ValueState.INVALID)
    return SemanticValue(ValueState.VALID, ("DATE", raw))


def _rfc3339_value(raw: Any) -> SemanticValue:
    rejected = _missing_or_invalid(raw)
    if rejected:
        return rejected
    text = raw.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return SemanticValue(ValueState.INVALID)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return SemanticValue(ValueState.AMBIGUOUS)
    canonical = parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return SemanticValue(ValueState.VALID, ("DATETIME", canonical))


def _calendar_time(raw: Any) -> SemanticValue:
    if raw is None:
        return MISSING
    if not isinstance(raw, Mapping):
        return SemanticValue(ValueState.INVALID)
    has_date, has_datetime = "date" in raw, "dateTime" in raw
    if has_date == has_datetime:
        return SemanticValue(ValueState.INVALID)
    if has_date:
        if set(raw) - {"date"}:
            return SemanticValue(ValueState.INVALID)
        value = raw.get("date")
        rejected = _missing_or_invalid(value)
        return rejected or _date_value(value.strip())
    if set(raw) - {"dateTime", "timeZone"}:
        return SemanticValue(ValueState.INVALID)
    if "timeZone" in raw and (not isinstance(raw["timeZone"], str)
                              or not raw["timeZone"].strip()):
        return SemanticValue(ValueState.INVALID)
    return _rfc3339_value(raw.get("dateTime"))


def _ical_time(raw: Any, parameters: Any = None) -> SemanticValue:
    rejected = _missing_or_invalid(raw)
    if rejected:
        return rejected
    text = raw.strip()
    parameters = parameters if isinstance(parameters, Mapping) else {}
    if parameters and any(key not in {"VALUE", "TZID"} for key in parameters):
        return SemanticValue(ValueState.INVALID)
    if parameters.get("VALUE") == "DATE" or _ICAL_DATE.fullmatch(text):
        if parameters.get("TZID") or not _ICAL_DATE.fullmatch(text):
            return SemanticValue(ValueState.INVALID)
        try:
            parsed = datetime.strptime(text, "%Y%m%d").date()
        except ValueError:
            return SemanticValue(ValueState.INVALID)
        return SemanticValue(ValueState.VALID, ("DATE", parsed.isoformat()))
    if parameters.get("TZID"):
        return SemanticValue(ValueState.AMBIGUOUS)
    try:
        if _ICAL_UTC.fullmatch(text):
            parsed = datetime.strptime(text, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        elif _ICAL_OFFSET.fullmatch(text):
            parsed = datetime.strptime(text, "%Y%m%dT%H%M%S%z")
        else:
            datetime.strptime(text, "%Y%m%dT%H%M%S")
            return SemanticValue(ValueState.AMBIGUOUS)
    except ValueError:
        return SemanticValue(ValueState.INVALID)
    return SemanticValue(ValueState.VALID,
                         ("DATETIME", parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")))


def _enum_value(raw: Any, allowed: set[str]) -> SemanticValue:
    rejected = _missing_or_invalid(raw)
    if rejected:
        return rejected
    normalized = raw.strip().upper()
    return (SemanticValue(ValueState.VALID, (normalized,)) if normalized in allowed
            else SemanticValue(ValueState.INVALID))


def _sequence(raw: Any) -> SemanticValue:
    if raw is None:
        return MISSING
    if type(raw) is not int or raw < 0:
        return SemanticValue(ValueState.INVALID)
    return SemanticValue(ValueState.VALID, raw)


def _opaque_marker(raw: Any) -> SemanticValue:
    rejected = _missing_or_invalid(raw)
    return rejected or SemanticValue(ValueState.VALID, (raw.strip(),))


def _duration(raw: Any) -> SemanticValue:
    rejected = _missing_or_invalid(raw)
    if rejected:
        return rejected
    text = raw.strip().upper()
    return (SemanticValue(ValueState.VALID, (text,)) if _DURATION.fullmatch(text)
            else SemanticValue(ValueState.INVALID))


def google_calendar_semantics(candidate: ActivityCandidate,
                              source: Mapping[str, Any]) -> SemanticOccurrence:
    """Strict adapter over a source-shaped Calendar event dictionary."""
    original = _calendar_time(source.get("originalStartTime"))
    recurrence = original if original.state is not ValueState.MISSING else MISSING
    return SemanticOccurrence(
        candidate=candidate, start=_calendar_time(source.get("start")),
        end=_calendar_time(source.get("end")), status=_enum_value(
            source.get("status"), {"CONFIRMED", "TENTATIVE", "CANCELLED"}),
        recurrence_id=recurrence, sequence=_sequence(source.get("sequence")),
        updated=_rfc3339_value(source.get("updated")),
        created=_rfc3339_value(source.get("created")), etag=_opaque_marker(source.get("etag")),
    )


def gmail_ical_semantics(candidate: ActivityCandidate,
                         properties: Mapping[str, Any]) -> SemanticOccurrence:
    """Strict adapter over already-parsed, direct VEVENT properties only."""
    def item(name: str) -> tuple[Any, Any]:
        raw = properties.get(name)
        if raw is None:
            return None, None
        if not isinstance(raw, tuple) or len(raw) != 2:
            return raw, {"unsupported": True}
        return raw

    start, start_params = item("DTSTART")
    end, end_params = item("DTEND")
    recurrence, recurrence_params = item("RECURRENCE-ID")
    return SemanticOccurrence(
        candidate=candidate, start=_ical_time(start, start_params),
        end=_ical_time(end, end_params), duration=_duration(properties.get("DURATION")),
        status=_enum_value(properties.get("STATUS"), {"CONFIRMED", "TENTATIVE", "CANCELLED"}),
        recurrence_id=_ical_time(recurrence, recurrence_params),
        sequence=_sequence(properties.get("SEQUENCE")),
        updated=_ical_time(properties.get("LAST-MODIFIED")),
        created=_ical_time(properties.get("CREATED")),
        method=_enum_value(properties.get("METHOD"), {"PUBLISH", "REQUEST", "REPLY", "ADD",
                                                               "CANCEL", "REFRESH", "COUNTER",
                                                               "DECLINECOUNTER"}),
    )


def _reason_for_state(value: SemanticValue) -> SemanticReasonCode | None:
    return {ValueState.INVALID: SemanticReasonCode.VALUE_INVALID,
            ValueState.AMBIGUOUS: SemanticReasonCode.VALUE_AMBIGUOUS,
            ValueState.MISSING: SemanticReasonCode.VALUE_MISSING}.get(value.state)


def _compare(name: str, left: SemanticValue, right: SemanticValue,
             reasons: set[SemanticReasonCode], evidence: list[str]) -> bool | None:
    for value in (left, right):
        state_reason = _reason_for_state(value)
        if state_reason:
            reasons.add(state_reason)
    if left.state is not ValueState.VALID or right.state is not ValueState.VALID:
        return None
    equal = left.value == right.value
    if name == "RECURRENCE_ID":
        reasons.add(SemanticReasonCode.RECURRENCE_ID_EQUAL if equal
                    else SemanticReasonCode.RECURRENCE_ID_CONFLICT)
    else:
        reasons.add(SemanticReasonCode[f"{name}_{'EQUAL' if equal else 'CHANGED'}"])
    evidence.append(f"{name}:{'EQUAL' if equal else 'CHANGED'}")
    return equal


def compare_semantics(previous: SemanticOccurrence,
                      current: SemanticOccurrence) -> SemanticDecision:
    """Compare only two already strongly identified occurrence candidates."""
    reasons: set[SemanticReasonCode] = set()
    evidence: list[str] = []
    if not strong_identity_reasons(previous.candidate, current.candidate):
        reasons.update((SemanticReasonCode.STRONG_IDENTITY_REQUIRED,
                        SemanticReasonCode.SEMANTIC_COMPARISON_NOT_POSSIBLE))
        result = SemanticDecisionType.INSUFFICIENT_SEMANTIC_DATA
    else:
        if (previous.recurrence_id.state is ValueState.MISSING
                and current.recurrence_id.state is ValueState.MISSING):
            recurrence = True  # Native recurrence identity is absent on both; none is invented.
        else:
            recurrence = _compare("RECURRENCE_ID", previous.recurrence_id,
                                  current.recurrence_id, reasons, evidence)
        start = _compare("START", previous.start, current.start, reasons, evidence)
        end = _compare("END", previous.end, current.end, reasons, evidence)
        # The SportAdmin adapter has no status field. Equal absence is part of
        # that provider's minimal contract, never an inferred active status.
        if (previous.candidate.source_type == current.candidate.source_type == "sportadmin"
                and previous.status.state is ValueState.MISSING
                and current.status.state is ValueState.MISSING):
            status = True
        else:
            status = _compare("STATUS", previous.status, current.status, reasons, evidence)
        sequence = _compare("SEQUENCE", previous.sequence, current.sequence, reasons, evidence)
        updated = _compare("UPDATED", previous.updated, current.updated, reasons, evidence)
        if ((previous.duration.state is ValueState.VALID and previous.end.state is ValueState.MISSING)
                or (current.duration.state is ValueState.VALID and current.end.state is ValueState.MISSING)):
            reasons.add(SemanticReasonCode.DURATION_PRESENT_WITHOUT_END)
        if recurrence is False:
            reasons.add(SemanticReasonCode.RECURRENCE_ID_CONFLICT)
            result = SemanticDecisionType.SOURCE_CONFLICT
        elif (status is False and previous.candidate.source_type != current.candidate.source_type
              and {previous.status.value, current.status.value} & {("CANCELLED",)}):
            reasons.add(SemanticReasonCode.ACTIVE_CANCELLED_CONFLICT)
            result = SemanticDecisionType.SOURCE_CONFLICT
        elif ({SemanticReasonCode.VALUE_INVALID, SemanticReasonCode.VALUE_AMBIGUOUS}
              & reasons):
            reasons.add(SemanticReasonCode.SEMANTIC_COMPARISON_NOT_POSSIBLE)
            result = SemanticDecisionType.INSUFFICIENT_SEMANTIC_DATA
        elif any(value is False for value in (start, end, status)):
            result = SemanticDecisionType.ACTIVITY_CHANGED
        elif any(value is None for value in (recurrence, start, end, status)):
            reasons.add(SemanticReasonCode.SEMANTIC_COMPARISON_NOT_POSSIBLE)
            result = SemanticDecisionType.INSUFFICIENT_SEMANTIC_DATA
        else:
            if sequence is False or updated is False:
                reasons.add(SemanticReasonCode.VERSION_METADATA_ONLY)
            result = SemanticDecisionType.NO_CHANGE
    return SemanticDecision(result, current.candidate.candidate_key,
                            previous.candidate.candidate_key,
                            tuple(sorted(reasons, key=lambda item: item.value)),
                            tuple(sorted(evidence)))


def compare_semantic_pairs(pairs: Sequence[tuple[SemanticOccurrence, SemanticOccurrence]],
                           ) -> tuple[SemanticDecision, ...]:
    return tuple(sorted((compare_semantics(old, new) for old, new in pairs),
                        key=lambda item: (item.current_key, item.previous_key,
                                          item.decision_type.value)))
