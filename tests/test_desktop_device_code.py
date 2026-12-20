"""The packaged app opens one local console for a device code and never sees the code itself."""
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tools import desktop_backend, ocean_lifecycle

REPOSITORY = Path(__file__).resolve().parents[1]


class Console:
    def __init__(self):
        self.returncode, self.terminated = None, False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated, self.returncode = True, 1

    def wait(self, timeout):
        return self.returncode


def requests(monkeypatch, *chunks):
    """Deliver the chunks one by one, then end of file; a callable runs between two reads."""
    pending = list(chunks)

    def waiting():
        while pending and callable(pending[0]):
            pending.pop(0)()
        return len(pending[0]) if pending else None

    monkeypatch.setattr(desktop_backend.sys, "stdin", type("Pipe", (), {"fileno": lambda self: 0})())
    monkeypatch.setattr(desktop_backend, "_waiting_bytes", waiting)
    monkeypatch.setattr(desktop_backend.os, "read", lambda _fd, _size: pending.pop(0))


def test_one_console_at_a_time_and_none_left_after_the_app_closes(monkeypatch):
    opened = []

    def open_console():
        opened.append(Console())
        return opened[-1]

    requests(monkeypatch, b"P", b"PP", lambda: setattr(opened[0], "returncode", 0), b"P")
    reply = io.StringIO()
    desktop_backend._reply_and_wait(reply, "http://127.0.0.1:49153", lambda: False, open_console)
    assert [console.terminated for console in opened] == [False, True]
    assert json.loads(reply.getvalue())["status"] == "ready"


def test_other_input_opens_nothing_and_a_failed_console_keeps_the_app_running(monkeypatch, capsys):
    attempts = []

    def refuse():
        attempts.append(1)
        raise OSError("no console")

    requests(monkeypatch, b"x", b"P", b"P")
    desktop_backend._reply_and_wait(io.StringIO(), "http://127.0.0.1:49153", lambda: False, refuse)
    assert len(attempts) == 2 and "konnte nicht geöffnet werden" in capsys.readouterr().err
    requests(monkeypatch, b"P")
    desktop_backend._reply_and_wait(io.StringIO(), "http://127.0.0.1:49153", lambda: False)


def test_without_a_terminal_nothing_is_read_or_created(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_backend.sys, "stdin", io.StringIO("ja\n"))
    assert desktop_backend._device_code_console(str(tmp_path), str(tmp_path), "own") == 1
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("answer,instance,status,expected", [
    ("ja", "own", "running", True), ("nein", "own", "running", False), ("", "own", "running", False),
    ("ja", "other", "running", False), ("ja", "own", "stopped", False),
])
def test_code_needs_consent_and_the_running_own_instance(tmp_path, monkeypatch, capsys, answer, instance, status, expected):
    source, workspace = tmp_path / "source", tmp_path / "workspace"
    (source / "mile201").mkdir(parents=True)
    (source / "mile201" / "__init__.py").touch()
    (source / "mile201" / "cli.py").write_text(
        "def main(argv):\n    print('called', *argv[:3])\n    return 0\n", encoding="utf-8")
    (workspace / "state").mkdir(parents=True)
    (workspace / "state" / "mile201.db").touch()
    (workspace / ocean_lifecycle.RUNTIME_STATE).write_text(json.dumps({"instance_id": instance}), encoding="utf-8")
    monkeypatch.setattr(ocean_lifecycle, "_control_request", lambda *_args, **_options: {"status": status})
    terminal = type("Terminal", (), {"isatty": lambda self: True})()
    monkeypatch.setattr(desktop_backend.sys, "stdin", terminal)
    monkeypatch.setattr(desktop_backend.sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(desktop_backend.sys, "path", list(sys.path))
    for name in ("mile201", "mile201.cli"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    answers = iter([answer, ""])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    try:
        result = desktop_backend._device_code_console(str(source), str(workspace), "own")
    finally:
        for name in ("mile201", "mile201.cli"):
            sys.modules.pop(name, None)
    output = capsys.readouterr()
    assert (result == 0, "called devices pair --db" in output.out) == (expected, expected)
    assert ("konnte nicht erzeugt werden" in output.err) == (answer == "ja" and not expected)


@pytest.mark.skipif(os.name != "nt", reason="Windows consoles")
def test_new_console_is_a_terminal_of_its_own(tmp_path, monkeypatch):
    """The real child must not inherit the app's pipes, or the code would reach them."""
    result = tmp_path / "result.txt"
    popen = subprocess.Popen

    def hidden(command, **options):
        startup = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)
        probe = (f"import sys; sys.path.insert(0, {str(REPOSITORY)!r}); from tools import desktop_backend as d; "
                 "from pathlib import Path; assert callable(d._device_code_console); "
                 f"Path({str(result)!r}).write_text(repr((sys.stdin.isatty(), sys.stdout.isatty(), sys.argv[1:])))")
        return popen([*command[:command.index("-c") + 1], probe, *command[-3:]], startupinfo=startup, **options)

    monkeypatch.setattr(desktop_backend.subprocess, "Popen", hidden)
    child = desktop_backend._open_device_code_console(tmp_path / "source", tmp_path / "workspace", "own")
    assert child.wait(timeout=60) == 0
    assert result.read_text() == repr((True, True, [str(tmp_path / "source"), str(tmp_path / "workspace"), "own"]))
