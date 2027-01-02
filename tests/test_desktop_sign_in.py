"""The packaged app signs its own window in, and only ever on the host it has started itself."""
from __future__ import annotations

import contextlib
import hashlib
import http.server
import io
import json
import os
import socket
import sqlite3
import sys
import threading
from types import SimpleNamespace

import pytest

from test_desktop_package_update import App
from tools import desktop_backend as backend, windows_job

TOKEN = "m201d_" + "a" * 43


@pytest.fixture
def devices(tmp_path, monkeypatch):
    """The device table of mile201 and the two functions of its package that the app uses."""
    path = tmp_path.resolve() / backend.DATABASE
    path.parent.mkdir()

    def run(statement, *values):
        with contextlib.closing(sqlite3.connect(path)) as db, db:
            return db.execute(statement, values).fetchall()

    run("CREATE TABLE device_credentials (id TEXT PRIMARY KEY, label TEXT, digest TEXT UNIQUE, revoked_at TEXT)")
    codes = set()

    class Database:
        def __init__(self, db_path):
            assert db_path == str(path)

        def enroll_device(self, pairing_digest, *, now, device_id, label, digest):
            codes.remove(pairing_digest)
            run("INSERT INTO device_credentials VALUES (?, ?, ?, NULL)", device_id, label, digest)
            return True

    def create_pairing_code(_database):
        codes.add(hashlib.sha256(b"once").hexdigest())
        return "once"

    monkeypatch.setitem(sys.modules, "mile201", SimpleNamespace(__path__=[]))
    monkeypatch.setitem(sys.modules, "mile201.db", SimpleNamespace(Mile201DB=Database))
    monkeypatch.setitem(sys.modules, "mile201.device_auth", SimpleNamespace(create_pairing_code=create_pairing_code))
    monkeypatch.setattr(sys, "path", list(sys.path))
    return run


def test_every_start_gives_the_same_device_a_new_token_until_it_is_revoked(devices, tmp_path):
    workspace = tmp_path.resolve()

    def device(token):
        digest = hashlib.sha256(token.encode()).hexdigest()
        return devices("SELECT id FROM device_credentials WHERE digest = ? AND revoked_at IS NULL", digest)

    assert backend._renew_device(workspace) is None
    first = backend._add_device(workspace / "source", workspace)
    second = backend._renew_device(workspace)
    assert device(second) and not device(first) and len(devices("SELECT id FROM device_credentials")) == 1
    assert "m201d_" not in (workspace / backend.DEVICE_FILE).read_text(encoding="utf-8")
    devices("UPDATE device_credentials SET revoked_at = 'now'")
    assert backend._renew_device(workspace) is None
    third = backend._add_device(workspace / "source", workspace)
    assert device(third) and len(devices("SELECT id FROM device_credentials")) == 2
    for damaged in ("{", "[]", '{"id": 1}'):
        (workspace / backend.DEVICE_FILE).write_text(damaged, encoding="utf-8")
        assert backend._renew_device(workspace) is None
    assert device(third)


def test_another_program_on_the_port_gets_nothing_and_the_start_ends(tmp_path, monkeypatch):
    received = []

    class Stranger(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            received.append((self.path, self.headers["Authorization"]))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        do_POST = do_GET

        def log_message(self, *_args):
            pass

    # Windows names the real owner of the port, which is this process and not the host (2).
    listener_pids = windows_job.loopback_listener_pids if os.name == "nt" else lambda _port: {os.getpid()}
    app = App(tmp_path, monkeypatch)
    app.start("1.0.0.0")
    (app.workspace / backend.DEVICE_FILE).write_text(json.dumps({"id": "x", "token": TOKEN}), encoding="utf-8")
    port, strangers = backend._reserve_port(""), []

    def someone_else_is_faster():
        strangers.append(http.server.ThreadingHTTPServer(("127.0.0.1", port), Stranger))
        threading.Thread(target=strangers[0].serve_forever, daemon=True).start()

    app.host, app.url = someone_else_is_faster, f"http://127.0.0.1:{port}"
    monkeypatch.setattr(backend, "_reserve_port", lambda _previous: port)
    monkeypatch.setattr(windows_job, "loopback_listener_pids", listener_pids)
    monkeypatch.setenv(backend.SIGN_IN_VARIABLE, "1")
    try:
        app.start("1.0.0.0")
    except backend.DesktopRuntimeError as error:
        message = str(error)
    else:
        message = "started"
    strangers[0].shutdown()
    strangers[0].server_close()
    assert received == []
    assert "anderes Programm" in message and len(app.answered) == 1


@pytest.mark.skipif(os.name != "nt", reason="the packaged app exists for Windows only")
def test_only_the_listener_on_the_loopback_address_counts():
    with socket.socket() as own, socket.socket() as everywhere:
        own.bind(("127.0.0.1", 0))
        everywhere.bind(("0.0.0.0", 0))
        assert windows_job.loopback_listener_pids(own.getsockname()[1]) == set()
        own.listen()
        everywhere.listen()
        assert windows_job.loopback_listener_pids(own.getsockname()[1]) == {os.getpid()}
        assert windows_job.loopback_listener_pids(everywhere.getsockname()[1]) == set()


def test_the_address_stays_the_same_unless_another_program_uses_it():
    port = backend._reserve_port("")
    assert backend._reserve_port(f"http://127.0.0.1:{port}") == port
    with socket.socket() as other:
        other.bind(("127.0.0.1", port))
        other.listen()
        assert backend._reserve_port(f"http://127.0.0.1:{port}") not in (0, port)
    assert backend._reserve_port("http://127.0.0.1:99999") > 0


@pytest.mark.parametrize("wanted,renewed,added,expected", [
    ("1", TOKEN, OSError("not needed"), TOKEN),
    ("1", None, TOKEN, TOKEN),
    ("1", None, OSError("no host"), None),
    ("1", OSError("database is busy"), TOKEN, None),  # a second device would not see the chats of the first
    (None, TOKEN, TOKEN, None),  # an older app refuses a message with an unknown field
])
def test_only_an_app_that_asks_gets_the_token_and_a_failure_does_not_stop_the_start(
        tmp_path, monkeypatch, capsys, wanted, renewed, added, expected):
    app, replies = App(tmp_path, monkeypatch), []

    def returns(outcome):
        def call(*_args):
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return call

    monkeypatch.setattr(backend, "_renew_device", returns(renewed))
    monkeypatch.setattr(backend, "_add_device", returns(added))
    monkeypatch.setattr(backend, "_reply_and_wait", lambda *args: replies.append(args))
    if wanted is None:
        monkeypatch.delenv(backend.SIGN_IN_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(backend.SIGN_IN_VARIABLE, wanted)
    app.start("1.0.0.0")
    assert replies[0][-1] == expected
    assert "m201d_" not in "".join(capsys.readouterr())


@pytest.mark.parametrize("error,lines", [
    (backend.DesktopRuntimeError(chr(0x1F6A2) * 5000), 1),  # written by the runtime for the person at the screen
    (OSError("C:/Users/name/private"), 0),  # written by a library, the app asks to try again
])
def test_the_app_learns_in_one_short_line_why_it_cannot_start(error, lines, tmp_path, monkeypatch, capsys):
    def fail(*_args, **_options):
        raise error

    monkeypatch.setattr(backend, "_serve", fail)
    monkeypatch.setattr(sys, "argv", ["desktop_backend", "--workspace", str(tmp_path.resolve() / "mile201"),
                                      "--resources", str(tmp_path), "--public-runtime-sha256", "a" * 64])
    assert backend.main() == 1
    answer = capsys.readouterr().out.splitlines()
    assert len(answer) == lines
    for line in answer:
        assert len(line.encode("utf-8")) < 4096  # the app reads no more than that
        assert json.loads(line) == {"schema": backend.SCHEMA, "status": "failed", "reason": str(error)[:300]}


def test_the_readiness_message_names_the_token_only_when_there_is_one(monkeypatch):
    monkeypatch.setattr(backend, "_waiting_bytes", lambda: None)
    messages = []
    for token in (None, TOKEN):
        reply = io.StringIO()
        backend._reply_and_wait(reply, "http://127.0.0.1:49153", lambda: False, device_token=token)
        messages.append(json.loads(reply.getvalue()))
    assert set(messages[0]) == {"schema", "status", "origin"}
    assert messages[1] == {**messages[0], "device_token": TOKEN}
