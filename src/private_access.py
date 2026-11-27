"""Small owner gate for a loopback app behind a trusted private HTTPS proxy.

The proxy terminates TLS. This WSGI gate checks a private scrypt credential on
every request and never trusts a client-supplied owner header. No sessions or
external identity service are involved.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from pathlib import Path

from family_rsvp import Hold


@dataclass(frozen=True, repr=False)
class OwnerCredential:
    username: str
    owner_login: str
    salt: bytes
    digest: bytes


def load_owner(path: Path) -> OwnerCredential:
    path = Path(path)
    try:
        if (not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077
                or path.parent.is_symlink() or path.parent.stat().st_mode & 0o077):
            raise ValueError
        value = json.loads(path.read_text())
        if not isinstance(value, dict) or set(value) != {
                "schema", "username", "owner_login", "scrypt_salt_hex", "scrypt_digest_hex"
        } or value["schema"] != 1:
            raise ValueError
        user, owner = value["username"], value["owner_login"]
        if (not isinstance(user, str) or not re.fullmatch(r"[A-Za-z0-9._-]{3,64}", user)
                or not isinstance(owner, str) or not re.fullmatch(r"[^@\s]+@[^@\s]+", owner)):
            raise ValueError
        salt = bytes.fromhex(value["scrypt_salt_hex"])
        digest = bytes.fromhex(value["scrypt_digest_hex"])
        if len(salt) != 16 or len(digest) != 32:
            raise ValueError
        return OwnerCredential(user, owner, salt, digest)
    except (OSError, ValueError, KeyError, TypeError):
        raise Hold("PRIVATE_OWNER_CONFIG_INVALID") from None


def _authorized(header: str | None, credential: OwnerCredential) -> bool:
    if not isinstance(header, str) or len(header) > 512 or not header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:], validate=True)
        username, password = decoded.split(b":", 1)
        if len(password) > 200 or len(username) > 64:
            return False
        user_ok = hmac.compare_digest(username, credential.username.encode("ascii"))
        derived = hashlib.scrypt(password, salt=credential.salt, n=16384,
                                 r=8, p=1, dklen=32)
        return user_ok and hmac.compare_digest(derived, credential.digest)
    except (ValueError, binascii.Error, UnicodeError):
        return False


DEMO_OWNER_DIGEST = bytes.fromhex(
    'fe0adfbbfe1e96148f991703662f87e382d8479dab541ee5e504969e1323ce00')


def require_real_owner(credential: OwnerCredential) -> None:
    """Reject the published synthetic password hash for private/live modes."""
    if (credential.owner_login.endswith('@example.invalid') or
            hmac.compare_digest(credential.digest, DEMO_OWNER_DIGEST)):
        raise Hold('OWNER_DEMO_CREDENTIAL_BLOCKED')


class OwnerGate:
    """Fail closed; inject the trusted owner identity only after Basic auth."""
    def __init__(self, app, credential: OwnerCredential):
        self.app, self.credential = app, credential

    def __call__(self, environ, start_response):
        if environ.get("PATH_INFO") == "/health" and environ.get("REQUEST_METHOD") == "GET":
            return self.app(environ, start_response)
        if environ.get("HTTP_X_FORWARDED_PROTO") != "https":
            return self._deny(start_response, "403 Forbidden", challenge=False)
        if not _authorized(environ.get("HTTP_AUTHORIZATION"), self.credential):
            return self._deny(start_response, "401 Unauthorized", challenge=True)
        trusted = dict(environ)
        trusted["REMOTE_ADDR"] = "127.0.0.1"
        trusted["HTTP_TAILSCALE_USER_LOGIN"] = self.credential.owner_login
        return self.app(trusted, start_response)

    @staticmethod
    def _deny(start_response, status: str, *, challenge: bool):
        body = b"Private access required\n"
        headers = [("Content-Type", "text/plain; charset=utf-8"),
                   ("Content-Length", str(len(body))),
                   ("Cache-Control", "no-store"),
                   ("Referrer-Policy", "no-referrer"),
                   ("X-Content-Type-Options", "nosniff")]
        if challenge:
            headers.append(("WWW-Authenticate", 'Basic realm="Family Activity Sync", charset="UTF-8"'))
        start_response(status, headers)
        return [body]
