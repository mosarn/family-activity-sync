"""Single-host fail-closed mutation interlock. No automatic initialization/reset."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path
import fcntl
import json
import os
import stat
import tempfile
import re
import pwd
import subprocess
from hashlib import sha256

DEFAULT_ROOT = Path.home() / '.config/family-activity-sync/control'
_HELD = ContextVar('a03_mutation_lock', default=None)


class SafetyError(ValueError):
    """Only value-free codes cross public boundaries."""


def require(condition, code='GATE_G_INVALID'):
    if not condition:
        raise SafetyError(code)


def private(path, directory=False):
    path = Path(path)
    require(path.is_absolute(), 'UNSAFE_PATH')
    require(not any(p.is_symlink() for p in (path, *path.parents)), 'UNSAFE_PATH')
    try:
        info = path.lstat()
        require(info.st_uid == os.getuid(), 'UNSAFE_OWNER')
        require(stat.S_IMODE(info.st_mode) == (0o700 if directory else 0o600), 'UNSAFE_MODE')
        require(stat.S_ISDIR(info.st_mode) if directory else
                stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'UNSAFE_FILE')
    except OSError:
        raise SafetyError('ARTIFACT_UNAVAILABLE') from None


def exact(obj, fields):
    require(type(obj) is dict and set(obj) == set(fields.split()), 'INVALID_SCHEMA')
    if 'schema_version' in obj:
        require(type(obj['schema_version']) is int and obj['schema_version'] == 1, 'INVALID_SCHEMA')
    return obj


def decode(content):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            require(key not in obj, 'DUPLICATE_FIELD')
            obj[key] = value
        return obj
    try:
        return json.loads(content, object_pairs_hook=unique)
    except SafetyError:
        raise
    except Exception:
        raise SafetyError('INVALID_JSON') from None


def read(path):
    private(path)
    try:
        value = decode(Path(path).read_bytes())
        if type(value) is dict and 'schema_version' in value:
            require(type(value['schema_version']) is int and value['schema_version'] == 1, 'INVALID_SCHEMA')
        return value
    except OSError:
        raise SafetyError('ARTIFACT_UNAVAILABLE') from None


def sync_dir(path, hook=lambda _: None):
    hook('before_directory_fsync')
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    hook('after_directory_fsync')


def publish(path, value, *, immutable=False, hook=lambda _: None):
    """Same-directory durable publication; immutable target never overwritten."""
    path = Path(path)
    private(path.parent, True)
    data = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    fd, name = tempfile.mkstemp(prefix='.stage-', dir=path.parent)
    temp = Path(name)
    try:
        os.fchmod(fd, 0o600)
        require(os.write(fd, data) == len(data), 'SHORT_WRITE')
        hook('before_file_fsync')
        os.fsync(fd)
        hook('after_file_fsync')
        os.close(fd)
        fd = -1
        hook('before_atomic_publish')
        if immutable:
            os.link(temp, path, follow_symlinks=False)
            temp.unlink()
        else:
            private(path) if path.exists() else None
            os.replace(temp, path)
        hook('after_atomic_publish')
        sync_dir(path.parent, hook)
    except OSError:
        raise SafetyError('DURABLE_PUBLICATION_FAILED') from None
    finally:
        if fd >= 0:
            os.close(fd)
        temp.unlink(missing_ok=True)


def bound_stage_name(identity, label):
    """Deterministic, non-authoritative stage name for one normal transaction."""
    require(type(identity) is str and len(identity) == 64 and
            all(c in '0123456789abcdef' for c in identity), 'NORMAL_IDENTITY_INVALID')
    require(type(label) is str and re.fullmatch(r'[a-z][a-z0-9-]{0,31}', label),
            'NORMAL_STAGE_INVALID')
    return f'.n4b-{identity}-{label}.stage'


def validate_bound_stage_metadata(stage, *, target=None):
    """Validate stage metadata without granting publication authority."""
    stage = Path(stage)
    require(stage.is_absolute() and not any(p.is_symlink() for p in (stage, *stage.parents)),
            'NORMAL_STAGE_INVALID')
    try:
        info = stage.lstat()
        require(info.st_uid == os.getuid() and stat.S_ISREG(info.st_mode) and
                stat.S_IMODE(info.st_mode) == 0o600, 'NORMAL_STAGE_INVALID')
        if info.st_nlink == 2:
            require(target is not None and Path(target).exists() and
                    Path(target).stat().st_ino == info.st_ino, 'NORMAL_STAGE_INVALID')
        else:
            require(info.st_nlink == 1, 'NORMAL_STAGE_INVALID')
    except OSError:
        raise SafetyError('NORMAL_STAGE_INVALID') from None


def validate_bound_stage(stage, expected, *, target=None):
    """Validate exact staged bytes, including the brief two-link immutable state."""
    stage = Path(stage)
    validate_bound_stage_metadata(stage, target=target)
    try:
        actual = stage.read_bytes()
        require(actual == expected and sha256(actual).digest() == sha256(expected).digest(),
                'NORMAL_STAGE_INVALID')
    except OSError:
        raise SafetyError('NORMAL_STAGE_INVALID') from None


def validate_expected_bound_stage(target, expected, *, identity, label):
    """Validate the deterministic stage against exact expected bytes, without mutation."""
    target = Path(target)
    stage = target.parent / bound_stage_name(identity, label)
    require(stage.exists() or stage.is_symlink(), 'NORMAL_STAGE_INVALID')
    validate_bound_stage(stage, expected, target=target)
    return stage


def authoritative_target_bytes(path, *, transient_stage=None):
    """Read a target only after validating final or exact link-stage metadata."""
    path = Path(path)
    try:
        require(path.is_absolute() and
                not any(p.is_symlink() for p in (path, *path.parents)),
                'NORMAL_PUBLICATION_CONFLICT')
        info = path.lstat()
        require(info.st_uid == os.getuid() and stat.S_ISREG(info.st_mode) and
                stat.S_IMODE(info.st_mode) == 0o600,
                'NORMAL_PUBLICATION_CONFLICT')
        if info.st_nlink == 2:
            # The only permitted non-final target is the precise crash window
            # after immutable link(stage, target) and before stage unlink.
            require(transient_stage is not None, 'NORMAL_PUBLICATION_CONFLICT')
            staged = Path(transient_stage).lstat()
            require(stat.S_ISREG(staged.st_mode) and staged.st_dev == info.st_dev and
                    staged.st_ino == info.st_ino and staged.st_nlink == 2,
                    'NORMAL_PUBLICATION_CONFLICT')
        else:
            require(info.st_nlink == 1, 'NORMAL_PUBLICATION_CONFLICT')
        return path.read_bytes()
    except SafetyError:
        raise
    except OSError:
        raise SafetyError('NORMAL_PUBLICATION_CONFLICT') from None


def validate_authoritative_target(path, expected):
    """Require final private metadata and exact caller-authorized bytes."""
    actual = authoritative_target_bytes(path)
    require(actual == expected and sha256(actual).digest() == sha256(expected).digest(),
            'NORMAL_PUBLICATION_CONFLICT')


def publish_bound(path, value, *, identity, label, immutable=False,
                  replace_from=None, hook=lambda _: None):
    """Crash-resumable publication using one exact transaction-bound stage.

    The stage never grants authority.  A surviving stage is accepted only when
    its canonical bytes are exactly the bytes already authorized by the caller.
    """
    path = Path(path)
    private(path.parent, True)
    data = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    stage = path.parent / bound_stage_name(identity, label)
    stage_exists = stage.exists() or stage.is_symlink()
    if stage_exists:
        validate_expected_bound_stage(path, data, identity=identity, label=label)
    else:
        if path.exists() or path.is_symlink():
            # A missing stage grants no reason to mutate.  First prove that the
            # authoritative target is a safe exact successor (already done) or
            # the safe exact predecessor authorized for mutable replacement.
            actual = authoritative_target_bytes(path)
            if actual == data:
                validate_authoritative_target(path, data)
                return
            predecessor = (json.dumps(replace_from, sort_keys=True,
                           separators=(',', ':')).encode()
                           if replace_from is not None else None)
            require(not immutable and predecessor is not None and
                    actual == predecessor, 'NORMAL_PUBLICATION_CONFLICT')
        hook(label + '_before_stage_write')
        fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            require(os.write(fd, data) == len(data), 'NORMAL_SHORT_WRITE')
            hook(label + '_after_stage_write')
            os.fsync(fd)
            hook(label + '_after_stage_fsync')
        finally:
            os.close(fd)
    validate_expected_bound_stage(path, data, identity=identity, label=label)

    if path.exists() or path.is_symlink():
        # The authoritative target is never trusted through a matching stage.
        # Reject unsafe target metadata before reading it or settling the stage.
        actual = authoritative_target_bytes(path, transient_stage=stage)
        if stage.exists() or stage.is_symlink():
            validate_expected_bound_stage(path, data, identity=identity, label=label)
        if actual == data:
            stage.unlink()
            sync_dir(path.parent, lambda point: hook(label + '_' + point))
            validate_authoritative_target(path, data)
            return
        require(not immutable and replace_from is not None and
                actual == json.dumps(replace_from, sort_keys=True,
                    separators=(',', ':')).encode(), 'NORMAL_PUBLICATION_CONFLICT')

    hook(label + '_before_publish')
    try:
        if immutable:
            os.link(stage, path, follow_symlinks=False)
            hook(label + '_after_link')
            stage.unlink()
        else:
            os.replace(stage, path)
            hook(label + '_after_replace')
        sync_dir(path.parent, lambda point: hook(label + '_' + point))
        validate_authoritative_target(path, data)
    except OSError:
        raise SafetyError('DURABLE_PUBLICATION_FAILED') from None


class Interlock:
    def __init__(self, root=None, *, hook=lambda _: None):
        self.root = Path(DEFAULT_ROOT if root is None else root)
        self.hook = hook

    def initialize(self):
        """Explicit local enrollment preparation only; refuses all existing roots."""
        require(not self.root.exists() and not self.root.is_symlink(), 'CONTROL_ALREADY_EXISTS')
        private(self.root.parent, True)
        self.root.mkdir(mode=0o700)
        sync_dir(self.root.parent, self.hook)
        fd = os.open(self.root / 'mutation.lock', os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        os.fsync(fd)
        os.close(fd)
        publish(self.root / 'enrollment.json', dict(schema_version=1, state='UNENROLLED',
                migration_root=None, manifest=None), immutable=True, hook=self.hook)

    def state(self):
        private(self.root, True)
        value = exact(read(self.root / 'enrollment.json'), 'schema_version state migration_root manifest')
        require(type(value['schema_version']) is int and value['schema_version'] == 1)
        require(value['state'] in ('UNENROLLED', 'MIGRATING', 'COMPLETE', 'RECOVERY_REQUIRED'))
        if value['state'] == 'UNENROLLED':
            require(value['migration_root'] is None and value['manifest'] is None)
        else:
            require(type(value['migration_root']) is str and type(value['manifest']) is str)
        return value

    @contextmanager
    def locked(self):
        held = _HELD.get()
        if held is not None:
            require(held.root == self.root and held.pid == os.getpid(), 'LOCK_CONTEXT_INVALID')
            yield held
            return
        private(self.root, True)
        path = self.root / 'mutation.lock'
        private(path)
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise SafetyError('MUTATION_BUSY') from None
            require(os.fstat(fd).st_ino == path.stat().st_ino, 'LOCK_REPLACED')
            self.pid = os.getpid()
            self.epoch = object()
            token = _HELD.set(self)
            try:
                self.state()
                yield self
            finally:
                _HELD.reset(token)
        finally:
            os.close(fd)

    def assert_locked(self):
        require(_HELD.get() is self and self.pid == os.getpid(), 'MUTATION_LOCK_REQUIRED')

    def enroll(self, root, digest):
        self.assert_locked()
        require(self.state()['state'] == 'UNENROLLED', 'ALREADY_ENROLLED')
        publish(self.root / 'enrollment.json', dict(schema_version=1, state='MIGRATING',
                migration_root=str(root), manifest=digest), hook=self.hook)

    def gate(self, root, digest):
        self.assert_locked()
        value = self.state()
        require(value['state'] == 'MIGRATING' and value['migration_root'] == str(root)
                and value['manifest'] == digest, 'MIGRATION_DISABLED')

    def recovery_required(self):
        """One-way disable used by restore procedure; no re-enable API."""
        with self.locked():
            value = self.state()
            value.update(state='RECOVERY_REQUIRED', migration_root=value['migration_root'] or '',
                         manifest=value['manifest'] or '')
            publish(self.root / 'enrollment.json', value, hook=self.hook)


def mutation_boundary(function):
    """Guard legacy mutations. COMPLETE alone does not authorize a normal transaction."""
    @wraps(function)
    def guarded(*args, **kwargs):
        interlock = _HELD.get() or Interlock()
        with interlock.locked():
            require(interlock.state()['state'] == 'UNENROLLED', 'LEGACY_MUTATION_INTERLOCKED')
            return function(*args, **kwargs)
    return guarded


@contextmanager
def legacy_mutation():
    interlock = _HELD.get() or Interlock()
    with interlock.locked():
        require(interlock.state()['state'] == 'UNENROLLED', 'LEGACY_MUTATION_INTERLOCKED')
        yield


def live_mutation_boundary(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        if kwargs.get('live', False):
            with legacy_mutation():
                return function(*args, **kwargs)
        return function(*args, **kwargs)
    return guarded


def mutation_context(function):
    @wraps(function)
    @contextmanager
    def guarded(*args, **kwargs):
        with legacy_mutation():
            with function(*args, **kwargs) as value:
                yield value
    return guarded


def opaque_errors(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except SafetyError:
            raise
        except Exception:
            raise SafetyError('GATE_G_OPERATION_FAILED') from None
    return guarded


_A03_PROCESS_TERMS = (
    'children-a03', 'children_a03', 'children_sportadmin_bootstrap',
    'children-sportadmin-bootstrap', 'children_persistence',
    'google_api_readonly_probe', 'children-google-readonly-probe',
    'gate_g_production_attempt', 'gate-g-production',
)


class _ProcessView:
    """Read-only host /proc adapter. No service control or process privileges."""

    proc = Path('/proc')

    def __init__(self):
        self.uid, self.gid, self.pid = os.getuid(), os.getgid(), os.getpid()
        self.username = pwd.getpwuid(self.uid).pw_name
        self.ticks = os.sysconf('SC_CLK_TCK')

    def pids(self):
        return {int(p.name) for p in self.proc.iterdir() if p.name.isdigit()}

    def owner(self, pid):
        return (self.proc / str(pid)).stat().st_uid

    def birth(self, pid):
        raw = (self.proc / str(pid) / 'stat').read_text()
        fields = raw[raw.rfind(')') + 2:].split()
        require(int(raw.split(' ', 1)[0]) == pid, 'PROCESS_IDENTITY_CHANGED')
        return (pid, int(fields[1]), int(fields[19]))

    def cmdline(self, pid):
        raw = (self.proc / str(pid) / 'cmdline').read_bytes()
        require(not raw or raw.endswith(b'\0'), 'PROCESS_METADATA_INVALID')
        return tuple(v.decode('utf-8', 'strict') for v in raw.rstrip(b'\0').split(b'\0')) if raw else ()

    def record(self, pid):
        path = self.proc / str(pid)
        birth = self.birth(pid)
        status = {}
        for line in (path / 'status').read_text().splitlines():
            key, sep, value = line.partition(':')
            if sep:
                require(key not in status, 'PROCESS_METADATA_INVALID')
                status[key] = value.strip()
        uids = tuple(map(int, status['Uid'].split()))
        gids = tuple(map(int, status['Gid'].split()))
        require(len(uids) == len(gids) == 4 and int(status['PPid']) == birth[1],
                'PROCESS_METADATA_INVALID')
        value = dict(birth=birth, owner=self.owner(pid), uids=uids, gids=gids,
                     args=self.cmdline(pid), comm=(path / 'comm').read_text().rstrip('\n'),
                     cgroup=tuple((path / 'cgroup').read_text().splitlines()))
        require(self.birth(pid) == birth, 'PROCESS_IDENTITY_CHANGED')
        return value

    def links(self, pid):
        path = self.proc / str(pid)
        # Let the kernel follow the proc magic link. Its rendered pathname may
        # not exist in our filesystem root even though the directory is readable.
        return _directory_identity(path / 'cwd'), os.readlink(path / 'exe')

    def manager(self):
        result = subprocess.run(
            ['/usr/bin/systemctl', 'show', f'user@{self.uid}.service',
             '--property=MainPID', '--property=ControlGroup', '--property=ActiveState'],
            capture_output=True, text=True, timeout=5, check=False,
            env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
        require(result.returncode == 0 and len(result.stdout) <= 4096,
                'PROCESS_VISIBILITY_INCOMPLETE')
        pairs = [line.split('=', 1) for line in result.stdout.splitlines()]
        require(all(len(pair) == 2 for pair in pairs), 'PROCESS_METADATA_INVALID')
        value = dict(pairs)
        require(len(pairs) == 3 and set(value) == {'MainPID', 'ControlGroup', 'ActiveState'},
                'PROCESS_METADATA_INVALID')
        return value

    def system_binary(self, name):
        # Check the public path's provenance, never treat argv[0] alone as identity.
        path = Path(name).resolve(strict=True)
        for part in (path, *path.parents):
            info = part.stat()
            require(info.st_uid == 0 and not info.st_mode & 0o022,
                    'PROCESS_VISIBILITY_INCOMPLETE')
        require(path.is_file(), 'PROCESS_VISIBILITY_INCOMPLETE')


def _directory_identity(path):
    info = os.stat(path)
    require(stat.S_ISDIR(info.st_mode), 'PROCESS_DIRECTORY_INVALID')
    return info.st_dev, info.st_ino


def _a03_command(args, project):
    command = ' '.join(args).lower()
    return any(term in command for term in _A03_PROCESS_TERMS) or str(project).lower() in command \
        or 'automations/children' in command


def _verified_service(record, view, project):
    """Three exact identities only; witnesses never exempt their other children."""
    witnesses = {record['birth'][0]: record}
    manager_value = None

    def witness(pid):
        value = view.record(pid)
        require(not _a03_command(value['args'], project), 'CONFLICTING_A03_PROCESS')
        if pid in witnesses:
            require(witnesses[pid] == value, 'PROCESS_IDENTITY_CHANGED')
        witnesses[pid] = value
        return value

    def same_user(value):
        return value['owner'] == view.uid and value['uids'] == (view.uid,) * 4 \
            and value['gids'] == (view.gid,) * 4

    def manager():
        nonlocal manager_value
        manager_value = view.manager()
        control = f'/user.slice/user-{view.uid}.slice/user@{view.uid}.service'
        require(manager_value['ActiveState'] == 'active' and manager_value['ControlGroup'] == control,
                'PROCESS_VISIBILITY_INCOMPLETE')
        value = witness(int(manager_value['MainPID']))
        require(same_user(value) and value['comm'] == 'systemd'
                and value['args'] in (('/usr/lib/systemd/systemd', '--user'),
                                      ('/lib/systemd/systemd', '--user'))
                and value['cgroup'] == ('0::' + control + '/init.scope',)
                and value['birth'][1] == 1, 'PROCESS_VISIBILITY_INCOMPLETE')
        parent = witness(1)
        require(parent['uids'] == (0,) * 4 and parent['gids'] == (0,) * 4
                and parent['birth'][2] <= value['birth'][2], 'PROCESS_VISIBILITY_INCOMPLETE')
        view.system_binary(value['args'][0])
        return value

    require(same_user(record), 'PROCESS_VISIBILITY_INCOMPLETE')
    args, comm = record['args'], record['comm']
    if comm == 'systemd':
        require(record == manager(), 'PROCESS_VISIBILITY_INCOMPLETE')
    elif args == ('(sd-pam)',) and comm == '(sd-pam)':
        parent = manager()
        require(record['birth'][1] == parent['birth'][0]
                and record['cgroup'] == parent['cgroup']
                and 0 <= record['birth'][2] - parent['birth'][2] <= view.ticks,
                'PROCESS_VISIBILITY_INCOMPLETE')
    elif comm == 'sshd' and len(args) == 1 and re.fullmatch(
            r'sshd: ' + re.escape(view.username) + r'@(?:pts/[0-9]+|notty)', args[0]):
        require(len(record['cgroup']) == 1 and re.fullmatch(
            rf'0::/user.slice/user-{view.uid}\.slice/session-[A-Za-z0-9]+\.scope',
            record['cgroup'][0]), 'PROCESS_VISIBILITY_INCOMPLETE')
        parent = witness(record['birth'][1])
        require(parent['owner'] == 0 and parent['uids'] == (0,) * 4 and parent['gids'] == (0,) * 4
                and parent['comm'] == 'sshd'
                and parent['args'] == (f'sshd: {view.username} [priv]',)
                and parent['birth'][2] <= record['birth'][2], 'PROCESS_VISIBILITY_INCOMPLETE')
    else:
        raise SafetyError('PROCESS_VISIBILITY_INCOMPLETE')
    for pid, value in witnesses.items():
        require(view.record(pid) == value, 'PROCESS_IDENTITY_CHANGED')
    if manager_value is not None:
        require(view.manager() == manager_value, 'PROCESS_IDENTITY_CHANGED')


@opaque_errors
def check_process_visibility(project):
    """Fail closed on unknown current-user metadata; exclude only this inspector PID.

    Call in the host process namespace immediately before production publication.
    This is a point-in-time precondition, not a replacement for the mutation lock.
    No ancestors, descendants, process-name lists or cgroups are exempted.
    """
    project = Path(project).resolve(strict=True)
    view = _ProcessView()
    require(project.is_absolute(), 'UNSAFE_PATH')
    try:
        project_identity = _directory_identity(project)
        for pid in sorted(view.pids() - {view.pid}):
            birth, owner = view.birth(pid), view.owner(pid)
            try:
                args = view.cmdline(pid)
            except PermissionError:
                require(owner != view.uid and view.owner(pid) == owner and view.birth(pid) == birth,
                        'PROCESS_VISIBILITY_INCOMPLETE')
                continue
            require(not _a03_command(args, project), 'CONFLICTING_A03_PROCESS')
            if not args:
                require(view.birth(pid) == birth and view.owner(pid) == owner and view.cmdline(pid) == args,
                        'PROCESS_IDENTITY_CHANGED')
                continue
            visible_links = None
            try:
                cwd, executable = view.links(pid)
            except PermissionError:
                if owner != view.uid:
                    require(view.owner(pid) == owner and view.birth(pid) == birth, 'PROCESS_IDENTITY_CHANGED')
                    continue
                record = view.record(pid)
                require(record['birth'] == birth and record['args'] == args and record['owner'] == owner,
                        'PROCESS_IDENTITY_CHANGED')
                _verified_service(record, view, project)
            else:
                visible_links = cwd, executable
                executable_name = Path(executable).name.lower()
                require(not (cwd == project_identity and
                             ('python' in executable_name or 'pytest' in executable_name)),
                        'CONFLICTING_A03_PROCESS')
            require(view.birth(pid) == birth and view.owner(pid) == owner and view.cmdline(pid) == args,
                    'PROCESS_IDENTITY_CHANGED')
            if visible_links is not None:
                require(view.links(pid) == visible_links, 'PROCESS_DIRECTORY_OR_EXECUTABLE_CHANGED')
                require(_directory_identity(project) == project_identity, 'PROCESS_DIRECTORY_OR_EXECUTABLE_CHANGED')
                require(view.birth(pid) == birth and view.owner(pid) == owner and view.cmdline(pid) == args,
                        'PROCESS_IDENTITY_CHANGED')
        require(_directory_identity(project) == project_identity, 'PROCESS_DIRECTORY_OR_EXECUTABLE_CHANGED')
    except SafetyError:
        raise
    except Exception:
        raise SafetyError('PROCESS_VISIBILITY_INCOMPLETE') from None
    return {'status': 'PASSED'}
