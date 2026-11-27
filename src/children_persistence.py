"""Private, atomic JSON snapshots for accepted Children occurrence state.

This module is deliberately offline and is not integrated with collection.  It
has an explicit schema, a single-writer publication lock, and opaque failures.
"""

from __future__ import annotations
from children_a03_mutation_interlock import mutation_boundary

import fcntl
import json
import os
import stat
import tempfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

from children_semantics import SemanticValue, ValueState
from children_state import OccurrenceState


SCHEMA_VERSION = 1
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_TOP_FIELDS = frozenset(("schema_version", "generation", "committed_at", "run_id",
                         "horizon_policy", "retention_policy", "records"))
_RECORD_FIELDS = frozenset(("record_id", "accepted_at", "last_observed_at",
                            "last_run_id", "state"))
_STATE_FIELDS = frozenset(("source_type", "native_source_id", "source_container_id",
                           "ical_uid", "start", "end", "status", "recurrence_id"))
_SEMANTIC_FIELDS = frozenset(("state", "value"))
_TIME_FIELDS = frozenset(("start", "end", "recurrence_id"))


class PersistenceError(RuntimeError):
    """A value-free persistence failure."""


class BaselineExistsError(PersistenceError):
    """Exclusive initialization refused because a baseline already exists."""


class LoadStatus(str, Enum):
    CURRENT = "CURRENT"
    RECOVERED_PREVIOUS = "RECOVERED_PREVIOUS"
    NO_STATE = "NO_STATE"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True, repr=False)
class PersistedOccurrence:
    record_id: str
    state: OccurrenceState
    accepted_at: str
    last_observed_at: str
    last_run_id: str

    def __repr__(self) -> str:
        return "<PersistedOccurrence: opaque>"


@dataclass(frozen=True, repr=False)
class Snapshot:
    generation: int
    committed_at: str
    run_id: str
    horizon_policy: str
    retention_policy: str
    records: tuple[PersistedOccurrence, ...]

    def __repr__(self) -> str:
        return "<Snapshot: opaque accepted state>"


@dataclass(frozen=True, repr=False)
class LoadResult:
    status: LoadStatus
    snapshot: Snapshot | None

    def __repr__(self) -> str:
        return f"<LoadResult: {self.status.value}>"


def _fail(message: str = "persistence validation failed") -> PersistenceError:
    return PersistenceError(message)


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _ensure_outside_project(path: Path) -> None:
    if not path.is_absolute():
        raise _fail("persistence path must be absolute")
    resolved = path.resolve(strict=False)
    if _is_within(resolved, _PROJECT_ROOT):
        raise _fail("persistence path must be outside project tree")


def _ensure_no_symlink_ancestors(path: Path) -> None:
    current = path
    while current != current.parent:
        if current.exists() and current.is_symlink():
            raise _fail("persistence path must not contain symlinks")
        current = current.parent


def _ensure_directory(path: Path) -> None:
    _ensure_outside_project(path)
    _ensure_no_symlink_ancestors(path)
    try:
        info = path.stat()
    except OSError as error:
        raise _fail("private persistence directory is unavailable") from error
    if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700:
        raise _fail("private persistence directory is unsafe")
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise _fail("private persistence directory is unsafe")


def _ensure_storage_path(path: Path) -> None:
    _ensure_outside_project(path)
    _ensure_directory(path.parent)
    if path.exists() or path.is_symlink():
        _ensure_private_file(path)


def _ensure_private_file(path: Path) -> None:
    if path.is_symlink():
        raise _fail("private persistence file is unsafe")
    try:
        info = path.stat()
    except OSError as error:
        raise _fail("private persistence file is unavailable") from error
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1):
        raise _fail("private persistence file is unsafe")
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise _fail("private persistence file is unsafe")


def _paths(path: Path) -> tuple[Path, Path]:
    suffix = path.suffix
    previous = path.with_name(f"{path.stem}.previous{suffix}")
    lock = path.with_name(f"{path.stem}.lock")
    return previous, lock


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _fail()
    return value


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    return _text(value)


def _timestamp(value: Any) -> str:
    text = _text(value)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as error:
        raise _fail() from error
    if (not text.endswith("Z") or parsed.tzinfo is None
            or parsed.astimezone(UTC).isoformat().replace("+00:00", "Z") != text):
        raise _fail()
    return text


def _exact_object(value: Any, fields: frozenset[str]) -> Mapping[str, Any]:
    if not isinstance(value, dict) or set(value) != fields:
        raise _fail()
    return value


def _semantic_to_json(name: str, semantic: SemanticValue) -> dict[str, Any]:
    if not isinstance(semantic, SemanticValue):
        raise _fail()
    state = semantic.state
    value = semantic.value
    if state is not ValueState.VALID:
        if value is not None:
            raise _fail()
        return {"state": state.value, "value": None}
    if name in _TIME_FIELDS:
        if (not isinstance(value, tuple) or len(value) != 2
                or value[0] not in {"DATE", "DATETIME"}
                or not isinstance(value[1], str) or not value[1]):
            raise _fail()
        try:
            if value[0] == "DATE":
                if date.fromisoformat(value[1]).isoformat() != value[1]:
                    raise _fail()
            else:
                _timestamp(value[1])
        except ValueError as error:
            raise _fail() from error
    elif name == "status":
        if (not isinstance(value, tuple) or len(value) != 1
                or value[0] not in {"CONFIRMED", "TENTATIVE", "CANCELLED"}):
            raise _fail()
    else:
        raise _fail()
    return {"state": state.value, "value": list(value)}


def _semantic_from_json(name: str, raw: Any) -> SemanticValue:
    item = _exact_object(raw, _SEMANTIC_FIELDS)
    try:
        state = ValueState(item["state"])
    except (TypeError, ValueError) as error:
        raise _fail() from error
    value = item["value"]
    if state is not ValueState.VALID:
        if value is not None:
            raise _fail()
        return SemanticValue(state)
    if not isinstance(value, list):
        raise _fail()
    semantic = SemanticValue(state, tuple(value))
    _semantic_to_json(name, semantic)
    return semantic


def _state_to_json(value: OccurrenceState) -> dict[str, Any]:
    if not isinstance(value, OccurrenceState):
        raise _fail()
    source_type = _text(value.source_type)
    native = _optional_text(value.native_source_id)
    container = _optional_text(value.source_container_id)
    uid = _optional_text(value.ical_uid)
    if (source_type == "gmail_ical" and native is not None) or (
            (source_type == "gmail_ical" or native is None) and uid is None):
        raise _fail("accepted state has no supported identity")
    return {"source_type": source_type, "native_source_id": native,
            "source_container_id": container, "ical_uid": uid,
            "start": _semantic_to_json("start", value.start),
            "end": _semantic_to_json("end", value.end),
            "status": _semantic_to_json("status", value.status),
            "recurrence_id": _semantic_to_json("recurrence_id", value.recurrence_id)}


def _state_from_json(raw: Any) -> OccurrenceState:
    item = _exact_object(raw, _STATE_FIELDS)
    value = OccurrenceState(
        source_type=_text(item["source_type"]),
        native_source_id=_optional_text(item["native_source_id"]),
        source_container_id=_optional_text(item["source_container_id"]),
        ical_uid=_optional_text(item["ical_uid"]),
        start=_semantic_from_json("start", item["start"]),
        end=_semantic_from_json("end", item["end"]),
        status=_semantic_from_json("status", item["status"]),
        recurrence_id=_semantic_from_json("recurrence_id", item["recurrence_id"]),
    )
    _state_to_json(value)
    return value


def _recurrence_key(value: SemanticValue) -> tuple[Any, ...]:
    if value.state is ValueState.VALID:
        return ("VALID", value.value)
    return (value.state.value,)


def _validate_records(records: tuple[PersistedOccurrence, ...]) -> None:
    record_ids: set[str] = set()
    native_aliases: set[tuple[str, str, str]] = set()
    ical_aliases: set[tuple[Any, ...]] = set()
    for record in records:
        if not isinstance(record, PersistedOccurrence):
            raise _fail()
        record_id = _text(record.record_id)
        if record_id in record_ids:
            raise _fail("duplicate accepted record")
        record_ids.add(record_id)
        _timestamp(record.accepted_at)
        _timestamp(record.last_observed_at)
        _text(record.last_run_id)
        _state_to_json(record.state)
        state = record.state
        if state.source_type != "gmail_ical" and state.native_source_id is not None:
            alias = (state.source_type, state.source_container_id or "", state.native_source_id)
            if alias in native_aliases:
                raise _fail("conflicting accepted identity")
            native_aliases.add(alias)
        if state.ical_uid is not None:
            alias = (state.ical_uid, *_recurrence_key(state.recurrence_id))
            if alias in ical_aliases:
                raise _fail("conflicting accepted identity")
            ical_aliases.add(alias)


def _snapshot_to_object(snapshot: Snapshot) -> dict[str, Any]:
    if not isinstance(snapshot, Snapshot) or type(snapshot.generation) is not int \
            or snapshot.generation < 1:
        raise _fail()
    _timestamp(snapshot.committed_at)
    _text(snapshot.run_id); _text(snapshot.horizon_policy); _text(snapshot.retention_policy)
    if not isinstance(snapshot.records, tuple):
        raise _fail()
    _validate_records(snapshot.records)
    records = []
    for record in snapshot.records:
        records.append({"record_id": record.record_id, "accepted_at": record.accepted_at,
                        "last_observed_at": record.last_observed_at,
                        "last_run_id": record.last_run_id,
                        "state": _state_to_json(record.state)})
    return {"schema_version": SCHEMA_VERSION, "generation": snapshot.generation,
            "committed_at": snapshot.committed_at, "run_id": snapshot.run_id,
            "horizon_policy": snapshot.horizon_policy,
            "retention_policy": snapshot.retention_policy, "records": records}


def _snapshot_from_object(raw: Any) -> Snapshot:
    item = _exact_object(raw, _TOP_FIELDS)
    if type(item["schema_version"]) is not int or item["schema_version"] != SCHEMA_VERSION:
        raise _fail("unsupported persistence schema")
    if type(item["generation"]) is not int or item["generation"] < 1:
        raise _fail()
    raw_records = item["records"]
    if not isinstance(raw_records, list):
        raise _fail()
    records = []
    for raw_record in raw_records:
        record = _exact_object(raw_record, _RECORD_FIELDS)
        records.append(PersistedOccurrence(
            record_id=_text(record["record_id"]), state=_state_from_json(record["state"]),
            accepted_at=_timestamp(record["accepted_at"]),
            last_observed_at=_timestamp(record["last_observed_at"]),
            last_run_id=_text(record["last_run_id"])))
    snapshot = Snapshot(item["generation"], _timestamp(item["committed_at"]),
                        _text(item["run_id"]), _text(item["horizon_policy"]),
                        _text(item["retention_policy"]), tuple(records))
    _snapshot_to_object(snapshot)
    return snapshot


def _decode(content: str) -> Snapshot:
    try:
        raw = json.loads(content)
    except (json.JSONDecodeError, UnicodeError) as error:
        raise _fail("persistence snapshot is invalid") from error
    return _snapshot_from_object(raw)


def _read_valid(path: Path) -> Snapshot:
    _ensure_private_file(path)
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise _fail("persistence snapshot is unavailable") from error
    return _decode(content)


def load_snapshot(path: Path) -> LoadResult:
    """Load current or recover previous without changing either file."""
    path = Path(path)
    _ensure_outside_project(path)
    try:
        _ensure_directory(path.parent)
    except PersistenceError:
        return LoadResult(LoadStatus.UNAVAILABLE, None)
    previous, _ = _paths(path)
    if path.is_symlink() or previous.is_symlink():
        return LoadResult(LoadStatus.UNAVAILABLE, None)
    current_exists = path.exists() or path.is_symlink()
    previous_exists = previous.exists() or previous.is_symlink()
    if current_exists:
        try:
            return LoadResult(LoadStatus.CURRENT, _read_valid(path))
        except PersistenceError:
            pass
    if previous_exists:
        try:
            return LoadResult(LoadStatus.RECOVERED_PREVIOUS, _read_valid(previous))
        except PersistenceError:
            pass
    if not current_exists and not previous_exists:
        return LoadResult(LoadStatus.NO_STATE, None)
    return LoadResult(LoadStatus.UNAVAILABLE, None)


def _stage(path: Path, content: bytes) -> Path:
    descriptor = -1
    temporary: Path | None = None
    try:
        descriptor, name = tempfile.mkstemp(prefix=f".{path.stem}.", suffix=".tmp",
                                            dir=path.parent)
        temporary = Path(name)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        _ensure_private_file(temporary)
        return temporary
    except (OSError, PersistenceError) as error:
        if descriptor >= 0:
            os.close(descriptor)
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        raise _fail("persistence staging failed") from error


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _lock_file(path: Path) -> int:
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags, 0o600)
        os.fchmod(descriptor, 0o600)
        _ensure_private_file(path)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return descriptor
    except (OSError, PersistenceError) as error:
        if "descriptor" in locals():
            os.close(descriptor)
        raise _fail("persistence writer is unavailable") from error


@mutation_boundary
def publish_snapshot(path: Path, snapshot: Snapshot, *, require_no_state: bool = False) -> None:
    """Atomically publish a validated whole snapshot and retain one predecessor."""
    path = Path(path)
    _ensure_storage_path(path)
    previous, lock = _paths(path)
    if previous.exists() or previous.is_symlink():
        _ensure_private_file(previous)
    encoded = (json.dumps(_snapshot_to_object(snapshot), sort_keys=True,
                          separators=(",", ":")) + "\n").encode("utf-8")
    lock_descriptor = _lock_file(lock)
    staged_new: Path | None = None
    staged_previous: Path | None = None
    staged_rollback: Path | None = None
    previous_replaced = False
    current_replaced = False
    try:
        if require_no_state and any(p.exists() or p.is_symlink() for p in (path, previous)):
            raise BaselineExistsError("baseline already exists")
        current: Snapshot | None = None
        current_bytes: bytes | None = None
        previous_bytes: bytes | None = None
        if path.exists():
            current = _read_valid(path)
            if snapshot.generation <= current.generation or snapshot.run_id == current.run_id:
                raise _fail("snapshot generation is stale")
            current_bytes = path.read_bytes()
        if previous.exists():
            try:
                _read_valid(previous)
                previous_bytes = previous.read_bytes()
            except PersistenceError:
                previous_bytes = None
        staged_new = _stage(path, encoded)
        if current_bytes is not None:
            staged_previous = _stage(previous, current_bytes)
            if previous_bytes is not None:
                staged_rollback = _stage(previous, previous_bytes)
            os.replace(staged_previous, previous)
            staged_previous = None
            previous_replaced = True
            _fsync_directory(path.parent)
        os.replace(staged_new, path)
        staged_new = None
        current_replaced = True
        _fsync_directory(path.parent)
    except PersistenceError:
        raise
    except OSError as error:
        if previous_replaced and not current_replaced:
            try:
                if staged_rollback is not None:
                    os.replace(staged_rollback, previous)
                    staged_rollback = None
                else:
                    previous.unlink(missing_ok=True)
                _fsync_directory(path.parent)
            except OSError:
                pass
        raise _fail("atomic persistence publication failed") from error
    finally:
        for temporary in (staged_new, staged_previous, staged_rollback):
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
        fcntl.flock(lock_descriptor, fcntl.LOCK_UN)
        os.close(lock_descriptor)
