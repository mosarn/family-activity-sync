"""Synthetic owner gate around the existing mobile Digest WSGI view."""
from __future__ import annotations

import base64
import io
import shutil
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults
from zoneinfo import ZoneInfo

import pytest

from demo_server import DemoApplication
from family_rsvp import Hold
from private_access import OwnerGate, load_owner


EXAMPLES = Path(__file__).resolve().parents[1] / "config/examples"


def _app(tmp_path):
    config, journal = tmp_path / "config", tmp_path / "journal"
    config.mkdir(mode=0o700)
    journal.mkdir(mode=0o700)
    for source, name in (("demo.example.json", "demo.json"),
                         ("svenskalag.example.json", "svenskalag.json"),
                         ("sportadmin.example.json", "sportadmin.json"),
                         ("private-access.example.json", "private-access.json")):
        shutil.copyfile(EXAMPLES / source, config / name)
        (config / name).chmod(0o600)
    now = datetime(2030, 11, 20, 10, tzinfo=ZoneInfo("Europe/Stockholm"))
    credential = load_owner(config / "private-access.json")
    app = DemoApplication(config, journal, clock=lambda: now,
                          owner_login=credential.owner_login, private=True)
    return OwnerGate(app, credential), app, config, journal, now


def _request(app, method, path, *, password=None, fields=None, proto="https", spoof=None):
    environ = {}
    setup_testing_defaults(environ)
    environ["REQUEST_METHOD"], environ["PATH_INFO"] = method, path
    environ["HTTP_X_FORWARDED_PROTO"] = proto
    if password is not None:
        value = base64.b64encode(("demo-owner:" + password).encode()).decode()
        environ["HTTP_AUTHORIZATION"] = "Basic " + value
    if spoof is not None:
        environ["HTTP_TAILSCALE_USER_LOGIN"] = spoof
    if fields is not None:
        body = urlencode(fields).encode()
        environ["wsgi.input"] = io.BytesIO(body)
        environ["CONTENT_LENGTH"] = str(len(body))
        environ["CONTENT_TYPE"] = "application/x-www-form-urlencoded"
    response = []
    body = b"".join(app(environ, lambda code, headers: response.append((code, headers))))
    return response[0][0], body.decode()


def test_unauthorized_get_post_and_header_spoof_denied(tmp_path):
    gate, app, _, journal, _ = _app(tmp_path)
    link = "/form/" + app.config["token"]
    for method in ("GET", "POST"):
        code, _ = _request(gate, method, link, spoof="demo@example.invalid",
                           fields={"d_svenskalag": "Y"} if method == "POST" else None)
        assert code.startswith("401")
    assert _request(gate, "GET", "/")[0].startswith("401")
    assert _request(gate, "GET", link, password="wrong")[0].startswith("401")
    assert _request(gate, "GET", link, password="synthetic-owner-passphrase-2030",
                    proto="http")[0].startswith("403")
    assert not list(journal.glob("RSVP-*.json"))


def test_authenticated_multi_answer_token_replay_and_restart(tmp_path):
    gate, app, config, journal, now = _app(tmp_path)
    password = "synthetic-owner-passphrase-2030"
    link = "/form/" + app.config["token"]
    assert _request(gate, "GET", "/form/" + "x" * 32, password=password)[0].startswith("404")
    code, page = _request(gate, "GET", link, password=password)
    assert code.startswith("200") and "Barn A" in page and "Barn C" in page
    fields = {"d_svenskalag": "Y", "d_sportadmin": "N",
              "c_sportadmin": "Syntetiskt förhinder"}
    code, result = _request(gate, "POST", link, password=password, fields=fields)
    assert code.startswith("200") and result.count("Confirmed with the synthetic provider") == 2
    assert len(list(journal.glob("RSVP-*.json"))) == 2
    assert all(provider.saves == 1 for provider in app.providers.values())
    credential = load_owner(config / "private-access.json")
    restarted = DemoApplication(config, journal, clock=lambda: now,
                                owner_login=credential.owner_login, private=True)
    again = OwnerGate(restarted, credential)
    code, result = _request(again, "POST", link, password=password, fields=fields)
    assert code.startswith("200") and result.count("Earlier answer remains confirmed") == 2
    assert all(provider.saves == 0 for provider in restarted.providers.values())


def test_owner_config_private_and_fail_closed(tmp_path):
    gate, app, config, _, _ = _app(tmp_path)
    path = config / "private-access.json"
    assert load_owner(path).owner_login == "demo@example.invalid"
    path.chmod(0o644)
    with pytest.raises(Hold, match="PRIVATE_OWNER_CONFIG_INVALID"):
        load_owner(path)
    assert _request(gate, "GET", "/health")[0].startswith("200")
