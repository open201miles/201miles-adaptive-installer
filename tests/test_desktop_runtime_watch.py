"""The packaged backend notices a dead runtime, and nothing it started outlives it."""
import io
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tools import desktop_backend

REPOSITORY = Path(__file__).resolve().parents[1]
windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows pipes and jobs")


def test_a_dead_runtime_ends_the_wait_although_the_app_is_still_open(monkeypatch):
    monkeypatch.setattr(desktop_backend, "_waiting_bytes", lambda: 0)
    monkeypatch.setattr(desktop_backend, "WATCH_INTERVAL", 0)
    alive = iter([True, True, False])
    with pytest.raises(desktop_backend.DesktopRuntimeError, match="unerwartet beendet"):
        desktop_backend._reply_and_wait(
            io.StringIO(), "http://127.0.0.1:49153", lambda: False, runtime_alive=lambda: next(alive))


@windows_only
def test_waiting_bytes_neither_blocks_nor_consumes():
    code = ("import os, time; from tools import desktop_backend as d\n"
            "def line(text): print(text, flush=True)\n"
            "line(d._waiting_bytes())\n"
            "while not d._waiting_bytes(): time.sleep(.01)\n"
            "line(d._waiting_bytes()); line(os.read(0, 10))\n"
            "while d._waiting_bytes() is not None: time.sleep(.01)\n"
            "line(d._parent_has_exited())\n")
    child = subprocess.Popen([sys.executable, "-c", code], cwd=REPOSITORY, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert child.stdout.readline().strip() == b"0"
    child.stdin.write(b"P")
    child.stdin.flush()
    assert [child.stdout.readline().strip() for _ in range(2)] == [b"1", b"b'P'"]
    child.stdin.close()
    assert child.stdout.readline().strip() == b"True" and child.wait(timeout=30) == 0
    child.stdout.close()


@windows_only
def test_a_killed_backend_takes_its_descendants_along():
    from tools import windows_job

    code = ("import subprocess, sys, time; from tools import desktop_backend as d\n"
            "d._end_descendants_with_this_process()\n"
            "flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], creationflags=flags)\n"
            "print(child.pid, flush=True); time.sleep(120)\n")
    backend = subprocess.Popen([sys.executable, "-c", code], cwd=REPOSITORY, stdout=subprocess.PIPE)
    descendant = int(backend.stdout.readline())
    assert windows_job.process_is_alive(descendant)
    backend.kill()
    backend.wait(timeout=30)
    backend.stdout.close()
    deadline = time.monotonic() + 15
    while windows_job.process_is_alive(descendant):
        assert time.monotonic() < deadline, "descendant outlived the backend"
        time.sleep(0.05)
