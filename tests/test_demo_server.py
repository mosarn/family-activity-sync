"""Synthetic demo contract: no service socket or provider network."""
from __future__ import annotations

import io
import socket
import shutil
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from wsgiref.util import setup_testing_defaults
from zoneinfo import ZoneInfo

import pytest

from demo_server import DemoApplication, install_demo_egress_guard


def _app(tmp_path):
    config = tmp_path / "config"
    journal = tmp_path / "journal"
    config.mkdir(mode=0o700)
    journal.mkdir(mode=0o700)
    examples = Path(__file__).parents[1] / "config/examples"
    for source, name in (("demo.example.json", "demo.json"),
                         ("svenskalag.example.json", "svenskalag.json"),
                         ("sportadmin.example.json", "sportadmin.json")):
        shutil.copyfile(examples / source, config / name)
        (config / name).chmod(0o600)
    now = datetime(2030, 11, 20, 10, tzinfo=ZoneInfo("Europe/Stockholm"))
    return DemoApplication(config, journal, clock=lambda: now), config, journal, now


def _request(app, method, path, fields=None):
    environ = {}
    setup_testing_defaults(environ)
    environ["REQUEST_METHOD"], environ["PATH_INFO"] = method, path
    if fields is not None:
        body = urlencode(fields).encode()
        environ["wsgi.input"] = io.BytesIO(body)
        environ["CONTENT_LENGTH"] = str(len(body))
        environ["CONTENT_TYPE"] = "application/x-www-form-urlencoded"
    status = []
    data = b"".join(app(environ, lambda code, headers: status.append((code, headers))))
    return status[0][0], data.decode()


def test_synthetic_digest_mobile_post_and_restart_persistence(tmp_path):
    app, config, journal, now = _app(tmp_path)
    link = "/form/" + app.config["token"]
    assert _request(app, "GET", "/health")[0] == "200 OK"
    assert link in _request(app, "GET", "/")[1]
    code, page = _request(app, "GET", link)
    assert code == "200 OK" and "Barn A" in page and "Barn C" in page
    assert "d_svenskalag" in page and "d_sportadmin" in page
    code, result = _request(app, "POST", link, {
        "d_svenskalag": "Y", "d_sportadmin": "N", "c_sportadmin": "Syntetiskt förhinder"})
    assert code == "200 OK" and result.count("Confirmed with the synthetic provider") == 2
    assert len(list(journal.glob("RSVP-*.json"))) == 2
    for invitation in app.invitations:
        record = app.journal.read(invitation)
        assert record["phase"] == "COMMITTED"
        assert record["submission_diagnostic"] == "VERIFIED_COMMITTED"
        assert record["submission_intent"]["decision"] == record["decision"]
        assert record["digest_binding"]["sent_proof_sha256"]
        assert app.providers[invitation.question_id].saves == 1
    again = DemoApplication(config, journal, clock=lambda: now)
    assert all(provider.saves == 0 for provider in again.providers.values())
    code, page = _request(again, "GET", link)
    assert code == "200 OK" and page.count("already confirmed") == 2
    code, result = _request(again, "POST", link, {
        "d_svenskalag": "Y", "d_sportadmin": "N", "c_sportadmin": "Syntetiskt förhinder"})
    assert code == "200 OK" and result.count("Earlier answer remains confirmed") == 2
    assert all(provider.saves == 0 for provider in again.providers.values())
    assert all(p.stat().st_mode & 0o077 == 0 for p in config.glob("*.json"))
    assert all(p.stat().st_mode & 0o077 == 0 for p in journal.glob("*"))


def test_demo_rejects_real_host_and_incomplete_state(tmp_path):
    app, config, journal, now = _app(tmp_path)
    sport = config / "sportadmin.json"
    sport.write_text(sport.read_text().replace("portal.example.invalid", "real.example.com"))
    with pytest.raises(Exception):
        DemoApplication(config, journal, clock=lambda: now)
    sport.write_text(sport.read_text().replace("real.example.com", "portal.example.invalid"))
    (config / "digest-demo.json").unlink()
    with pytest.raises(Exception):
        DemoApplication(config, journal, clock=lambda: now)


def test_demo_process_blocks_external_connect_before_network_call(monkeypatch):
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    try:
        install_demo_egress_guard()
        fake_socket = object()
        with pytest.raises(OSError, match="outbound network disabled"):
            socket.socket.connect(fake_socket, ("198.51.100.1", 80))
        assert socket.socket.connect_ex(fake_socket, ("198.51.100.1", 80)) == 13
    finally:
        monkeypatch.setattr(socket.socket, "connect", original_connect)
        monkeypatch.setattr(socket.socket, "connect_ex", original_connect_ex)
