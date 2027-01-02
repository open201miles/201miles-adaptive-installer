"""The packaged app signs its own window in, once, and keeps its address between starts."""
from __future__ import annotations

import http.server
import io
import json
import socket
import sys
import threading
import urllib.error
from types import SimpleNamespace

import pytest

from test_desktop_package_update import App
from tools import desktop_backend as backend


class Host:
    """The two device endpoints of mile201, and the code that only its own database can create."""

    def __init__(self):
        self.codes, self.tokens, self.status = set(), [], None
        host = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def answer(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                known = self.headers["Authorization"] in [f"Bearer {token}" for token in host.tokens]
                self.answer(host.status or (200 if known else 401), {})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path != "/api/device-auth/enroll" or self.headers["Origin"] != host.origin:
                    return self.answer(403, {})
                host.codes.remove(body["code"])
                host.tokens.append("m201d_" + str(len(host.tokens)) * 43)
                self.answer(201, {"token": host.tokens[-1]})

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def host(monkeypatch):
    host = Host()

    def create_pairing_code(_database):
        host.codes.add("once")
        return "once"

    monkeypatch.setitem(sys.modules, "mile201", SimpleNamespace(__path__=[]))
    monkeypatch.setitem(sys.modules, "mile201.db", SimpleNamespace(Mile201DB=lambda db_path: db_path))
    monkeypatch.setitem(sys.modules, "mile201.device_auth", SimpleNamespace(create_pairing_code=create_pairing_code))
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")  # nothing may go through a proxy
    yield host
    host.server.shutdown()
    host.server.server_close()


def test_the_app_stays_the_same_device_until_it_is_revoked(host, tmp_path):
    workspace = tmp_path.resolve()
    (workspace / "state").mkdir()
    (workspace / "state" / "mile201.db").touch()

    def sign_in():
        return backend._sign_in(workspace / "source", workspace, host.origin)

    first = sign_in()
    assert sign_in() == first and host.tokens == [first] and not host.codes
    host.status = 503  # a host in trouble says nothing about the device
    with pytest.raises(urllib.error.HTTPError):
        sign_in()
    host.status = None
    assert sign_in() == first
    host.tokens[0] = "revoked"
    second = sign_in()
    assert second != first and sign_in() == second
    for damaged in ("{", "[]", '{"token": 1}'):
        (workspace / backend.DEVICE_FILE).write_text(damaged, encoding="utf-8")
        assert sign_in() == host.tokens[-1]


def test_the_address_stays_the_same_unless_another_program_uses_it():
    port = backend._reserve_port("")
    assert backend._reserve_port(f"http://127.0.0.1:{port}") == port
    with socket.socket() as other:
        other.bind(("127.0.0.1", port))
        other.listen()
        assert backend._reserve_port(f"http://127.0.0.1:{port}") not in (0, port)
    assert backend._reserve_port("http://127.0.0.1:99999") > 0


@pytest.mark.parametrize("wanted,outcome,expected", [
    ("1", "m201d_" + "a" * 43, "m201d_" + "a" * 43),
    ("1", OSError("no host"), None),
    (None, "m201d_" + "a" * 43, None),  # an older app refuses a message with an unknown field
])
def test_only_an_app_that_asks_gets_the_token_and_a_failure_does_not_stop_the_start(
        tmp_path, monkeypatch, capsys, wanted, outcome, expected):
    app, replies = App(tmp_path, monkeypatch), []

    def sign_in(*_args):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(backend, "_sign_in", sign_in)
    monkeypatch.setattr(backend, "_reply_and_wait", lambda *args: replies.append(args))
    if wanted is None:
        monkeypatch.delenv(backend.SIGN_IN_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(backend.SIGN_IN_VARIABLE, wanted)
    app.start("1.0.0.0")
    assert replies[0][-1] == expected
    assert "m201d_" not in "".join(capsys.readouterr())


def test_the_readiness_message_names_the_token_only_when_there_is_one(monkeypatch):
    monkeypatch.setattr(backend, "_waiting_bytes", lambda: None)
    messages = []
    for token in (None, "m201d_" + "a" * 43):
        reply = io.StringIO()
        backend._reply_and_wait(reply, "http://127.0.0.1:49153", lambda: False, device_token=token)
        messages.append(json.loads(reply.getvalue()))
    assert set(messages[0]) == {"schema", "status", "origin"}
    assert messages[1] == {**messages[0], "device_token": "m201d_" + "a" * 43}
