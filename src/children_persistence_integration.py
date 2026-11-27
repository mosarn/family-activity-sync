"""Narrow offline orchestration of accepted A03 state across synthetic runs."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Sequence

from children_identity import ActivityCandidate, SourceRead, strong_identity_reasons
from children_persistence import (LoadStatus, PersistedOccurrence, PersistenceError,
                                  Snapshot, load_snapshot, publish_snapshot)
from children_semantics import SemanticOccurrence
from children_state import (OccurrenceState, StateDecision, StateDecisionType,
                            StateReasonCode, compare_with_state, occurrence_state)


class IntegrationError(RuntimeError):
    """A value-free orchestration failure."""


class IntegrationStatus(str, Enum):
    READY = "READY"
    NO_STATE = "NO_STATE"
    RECOVERED_READ_ONLY = "RECOVERED_READ_ONLY"
    PERSISTENCE_UNAVAILABLE = "PERSISTENCE_UNAVAILABLE"


@dataclass(frozen=True, repr=False)
class RunContext:
    run_id: str
    committed_at: str
    horizon_policy: str
    retention_policy: str

    def __repr__(self) -> str:
        return "<RunContext: opaque>"


@dataclass(frozen=True, repr=False)
class Approval:
    current_index: int
    new_record_id: str | None = None

    def __repr__(self) -> str:
        return "<Approval: opaque explicit transition>"


@dataclass(frozen=True, repr=False)
class RunOutcome:
    current_index: int | None
    decision: StateDecision
    record_id: str | None = None
    proposed_state: OccurrenceState | None = None

    def __repr__(self) -> str:
        return "<RunOutcome: opaque decision>"


@dataclass(frozen=True, repr=False)
class RunResult:
    persistence_status: IntegrationStatus
    outcomes: tuple[RunOutcome, ...]
    published: bool

    def __repr__(self) -> str:
        return (f"<RunResult: {self.persistence_status.value}; "
                f"outcomes={len(self.outcomes)}; published={self.published}>")


def _prior_candidate(record: PersistedOccurrence) -> ActivityCandidate:
    state = record.state
    return ActivityCandidate(
        candidate_key="accepted-state", source_type=state.source_type,
        native_source_id=state.native_source_id,
        source_container_id=state.source_container_id, ical_uid=state.ical_uid)


def _decision(kind: StateDecisionType, reason: StateReasonCode) -> StateDecision:
    return StateDecision(kind, (reason,))


def _status(load_status: LoadStatus) -> IntegrationStatus:
    return {LoadStatus.CURRENT: IntegrationStatus.READY,
            LoadStatus.NO_STATE: IntegrationStatus.NO_STATE,
            LoadStatus.RECOVERED_PREVIOUS: IntegrationStatus.RECOVERED_READ_ONLY,
            LoadStatus.UNAVAILABLE: IntegrationStatus.PERSISTENCE_UNAVAILABLE}[load_status]


def _combined_reads(source_reads: Sequence[SourceRead]) -> dict[str, SourceRead]:
    grouped: dict[str, list[SourceRead]] = {}
    for read in source_reads:
        if not isinstance(read, SourceRead):
            raise IntegrationError("source reads are invalid")
        grouped.setdefault(read.source_type, []).append(read)
    return {source: SourceRead(
        source, complete=all(item.complete and not item.paginated and not item.bounded
                             for item in reads),
        paginated=any(item.paginated for item in reads),
        bounded=any(item.bounded for item in reads))
        for source, reads in grouped.items()}


def _validate_inputs(current: Sequence[SemanticOccurrence], context: RunContext,
                     approvals: Sequence[Approval]) -> dict[int, Approval]:
    if not isinstance(context, RunContext):
        raise IntegrationError("run context is invalid")
    for occurrence in current:
        if not isinstance(occurrence, SemanticOccurrence):
            raise IntegrationError("current observations are invalid")
    indexed: dict[int, Approval] = {}
    for approval in approvals:
        if (not isinstance(approval, Approval) or type(approval.current_index) is not int
                or approval.current_index < 0 or approval.current_index >= len(current)
                or approval.current_index in indexed):
            raise IntegrationError("approvals are invalid")
        indexed[approval.current_index] = approval
    return indexed


def _proposed(occurrence: SemanticOccurrence) -> OccurrenceState:
    try:
        return occurrence_state(occurrence)
    except (TypeError, ValueError) as error:
        raise IntegrationError("proposed state is invalid") from error


def process_run(
    storage_path: Path,
    current: Sequence[SemanticOccurrence],
    context: RunContext,
    *,
    approvals: Sequence[Approval] = (),
    source_reads: Sequence[SourceRead] = (),
) -> RunResult:
    """Compare a bounded synthetic run and publish only explicitly approved transitions."""
    current = tuple(current)
    load = load_snapshot(Path(storage_path))
    status = _status(load.status)
    if status is IntegrationStatus.PERSISTENCE_UNAVAILABLE:
        return RunResult(status, (), False)
    approval_map = _validate_inputs(current, context, approvals)
    reads = _combined_reads(source_reads)
    records = tuple(load.snapshot.records) if load.snapshot is not None else ()
    outcomes: list[RunOutcome] = []
    observed_records: set[str] = set()

    for index, occurrence in enumerate(current):
        matches = [record for record in records if strong_identity_reasons(
            _prior_candidate(record), occurrence.candidate)]
        if len(matches) > 1:
            decision = _decision(StateDecisionType.SOURCE_CONFLICT,
                                 StateReasonCode.STRONG_IDENTITY_CONFLICT)
            outcomes.append(RunOutcome(index, decision))
            continue
        if len(matches) == 1:
            record = matches[0]
            observed_records.add(record.record_id)
            decision = compare_with_state(occurrence, record.state)
            proposal = (_proposed(occurrence)
                        if decision.decision_type is StateDecisionType.ACTIVITY_CHANGED else None)
            outcomes.append(RunOutcome(index, decision, record.record_id, proposal))
            continue
        first_sighting = compare_with_state(occurrence, None)
        if first_sighting.decision_type is StateDecisionType.NEW_ACTIVITY_CANDIDATE:
            outcomes.append(RunOutcome(index, first_sighting,
                                       proposed_state=_proposed(occurrence)))
        elif len(records) == 1:
            decision = compare_with_state(occurrence, records[0].state)
            outcomes.append(RunOutcome(index, decision, records[0].record_id))
        else:
            outcomes.append(RunOutcome(
                index, _decision(StateDecisionType.INSUFFICIENT_IDENTITY,
                                 StateReasonCode.STRONG_IDENTITY_NOT_PROVEN)))

    for record in sorted(records, key=lambda item: item.record_id):
        if record.record_id in observed_records:
            continue
        read = reads.get(record.state.source_type)
        if read is None:
            continue
        decision = compare_with_state(None, record.state, read)
        if decision is not None:
            outcomes.append(RunOutcome(None, decision, record.record_id))

    outcome_by_index = {outcome.current_index: outcome for outcome in outcomes
                        if outcome.current_index is not None}
    blocked_records = {
        outcome.record_id for outcome in outcomes
        if outcome.record_id is not None and outcome.decision.decision_type in {
            StateDecisionType.SOURCE_CONFLICT,
            StateDecisionType.INSUFFICIENT_IDENTITY,
            StateDecisionType.INCOMPLETE_SOURCE,
        }
    }
    replacements: dict[str, PersistedOccurrence] = {}
    additions: list[PersistedOccurrence] = []
    used_new_ids = {record.record_id for record in records}
    for index, approval in sorted(approval_map.items()):
        outcome = outcome_by_index[index]
        kind = outcome.decision.decision_type
        if kind is StateDecisionType.NEW_ACTIVITY_CANDIDATE:
            if (not isinstance(approval.new_record_id, str) or not approval.new_record_id.strip()
                    or approval.new_record_id in used_new_ids):
                raise IntegrationError("new acceptance is invalid")
            used_new_ids.add(approval.new_record_id)
            additions.append(PersistedOccurrence(
                approval.new_record_id, outcome.proposed_state,
                context.committed_at, context.committed_at, context.run_id))  # type: ignore[arg-type]
        elif kind is StateDecisionType.ACTIVITY_CHANGED:
            if approval.new_record_id is not None or outcome.record_id in replacements:
                raise IntegrationError("change approval is invalid")
            if outcome.record_id in blocked_records:
                continue
            prior = next(record for record in records if record.record_id == outcome.record_id)
            replacements[prior.record_id] = replace(
                prior, state=outcome.proposed_state,
                last_observed_at=context.committed_at,
                last_run_id=context.run_id)  # type: ignore[arg-type]
        else:
            raise IntegrationError("approval does not authorize a state transition")

    if not additions and not replacements:
        return RunResult(status, tuple(outcomes), False)
    if status is IntegrationStatus.RECOVERED_READ_ONLY:
        return RunResult(status, tuple(outcomes), False)
    new_records = tuple(replacements.get(record.record_id, record) for record in records)
    new_records += tuple(additions)
    generation = load.snapshot.generation + 1 if load.snapshot is not None else 1
    snapshot = Snapshot(generation, context.committed_at, context.run_id,
                        context.horizon_policy, context.retention_policy, new_records)
    try:
        publish_snapshot(Path(storage_path), snapshot)
    except PersistenceError as error:
        raise IntegrationError("approved state publication failed") from error
    return RunResult(status, tuple(outcomes), True)
