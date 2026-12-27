"""Windows operations used only by the explicitly enabled fixture cycle."""
from __future__ import annotations

import base64
import ctypes
import json
import subprocess
import uuid
from contextlib import contextmanager
from ctypes import wintypes as w
from pathlib import Path


class WindowsProbeError(RuntimeError):
    """A native Windows operation could not be independently confirmed."""


_APPX = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
switch ($request.action) {
    'query' {
        $options = @{Name = [string]$request.name}
        if ($request.all_users) { $options['AllUsers'] = $true }
        $rows = @(Get-AppxPackage @options | ForEach-Object {
            [ordered]@{
                name = [string]$_.Name; publisher = [string]$_.Publisher; version = [string]$_.Version
                architecture = [string]$_.Architecture; family = [string]$_.PackageFamilyName
                full_name = [string]$_.PackageFullName
                user_states = @($_.PackageUserInformation | ForEach-Object { [string]$_.InstallState })
            }
        })
        @{rows=$rows} | ConvertTo-Json -Compress -Depth 4
    }
    'add' { Add-AppxPackage -Path ([string]$request.path) }
    'remove' { Remove-AppxPackage -Package ([string]$request.full_name) }
    default { throw 'Unsupported fixture operation' }
}
"""


def _appx(action: str, **data) -> dict:
    system_path = ctypes.create_unicode_buffer(32768)
    directory = _api(_kernel(), "GetSystemDirectoryW", w.UINT, w.LPWSTR, w.UINT)
    if not 0 < directory(system_path, len(system_path)) < len(system_path):
        raise WindowsProbeError("Das Windows-Systemverzeichnis konnte nicht gelesen werden.")
    powershell = Path(system_path.value) / "WindowsPowerShell/v1.0/powershell.exe"
    encoded = base64.b64encode(_APPX.encode("utf-16-le")).decode("ascii")
    response = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        input=json.dumps({"action": action, **data}), encoding="utf-8", capture_output=True, timeout=300,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if response.returncode != 0:
        if action == "query" and data.get("all_users"):
            raise WindowsProbeError(
                f"Get-AppxPackage -AllUsers ist fehlgeschlagen (Exit {response.returncode}). "
                "Der Test benötigt Administratorrechte zur Lesebestätigung aller Profile."
            )
        raise WindowsProbeError(f"Appx-Cmdlet {action} fehlgeschlagen (Exit {response.returncode}).")
    return json.loads(response.stdout) if response.stdout.strip() else {}


def registrations(name: str, *, all_users: bool = False) -> list[dict]:
    return _appx("query", name=name, all_users=all_users)["rows"]


def add(path: Path) -> None:
    _appx("add", path=str(path))


def remove(full_name: str) -> None:
    _appx("remove", full_name=full_name)


def _api(dll, name, returns, *args):
    call = getattr(dll, name)
    call.restype = returns
    call.argtypes = args
    return call


def _kernel():
    return ctypes.WinDLL("kernel32", use_last_error=True)


@contextmanager
def locked_package(path: Path):
    """Allow SignTool and Appx to read the same private snapshot without replacement."""
    kernel = _kernel()
    open_file = _api(kernel, "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD,
                     w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
    close = _api(kernel, "CloseHandle", w.BOOL, w.HANDLE)
    handle = open_file(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise WindowsProbeError("Das kopierte Fixture-Paket kann nicht gegen Änderungen gesichert werden.")
    try:
        yield
    finally:
        close(handle)


class _Guid(ctypes.Structure):
    _fields_ = [("data1", w.DWORD), ("data2", w.WORD), ("data3", w.WORD), ("data4", w.BYTE * 8)]


def activate(app_id: str) -> int:
    ole = ctypes.WinDLL("ole32")
    guid_ref = ctypes.POINTER(_Guid)
    init = _api(ole, "CoInitializeEx", ctypes.c_long, w.LPVOID, w.DWORD)
    create = _api(ole, "CoCreateInstance", ctypes.c_long, guid_ref, w.LPVOID, w.DWORD, guid_ref,
                  ctypes.POINTER(w.LPVOID))
    _api(ole, "CoUninitialize", None)
    clsid = _Guid.from_buffer_copy(uuid.UUID("45ba127d-10a8-46ea-8ab7-56ea9078943c").bytes_le)
    iid = _Guid.from_buffer_copy(uuid.UUID("2e941141-7f97-4756-ba1d-9decde894a3d").bytes_le)
    if init(None, 2) < 0:
        raise WindowsProbeError("COM-Aktivierungsmanager konnte nicht initialisiert werden.")
    try:
        manager = w.LPVOID()
        if create(ctypes.byref(clsid), None, 4, ctypes.byref(iid), ctypes.byref(manager)) < 0:
            raise WindowsProbeError("IApplicationActivationManager ist nicht verfügbar.")
        vtable = ctypes.cast(manager, ctypes.POINTER(ctypes.POINTER(w.LPVOID))).contents
        release = ctypes.WINFUNCTYPE(w.ULONG, w.LPVOID)(vtable[2])
        call = ctypes.WINFUNCTYPE(ctypes.c_long, w.LPVOID, w.LPCWSTR, w.LPCWSTR,
                                 w.DWORD, ctypes.POINTER(w.DWORD))(vtable[3])
        try:
            pid = w.DWORD()
            status = call(manager, app_id, None, 2, ctypes.byref(pid))
            if status < 0 or not pid.value:
                raise WindowsProbeError(f"Win32-App-Aktivierung fehlgeschlagen (HRESULT {status & 0xFFFFFFFF:08X}).")
            return pid.value
        finally:
            release(manager)
    finally:
        ole.CoUninitialize()


class OwnedShell:
    """Hold and recheck the native process identity before posting WM_CLOSE."""

    def __init__(self, pid: int, package_full_name: str, executable: str):
        self.pid = pid
        kernel = _kernel()
        open_process = _api(kernel, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        self._close = _api(kernel, "CloseHandle", w.BOOL, w.HANDLE)
        self._wait = _api(kernel, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
        identity = _api(kernel, "GetPackageFullName", w.LONG, w.HANDLE, ctypes.POINTER(w.DWORD), w.LPWSTR)
        image_path = _api(kernel, "QueryFullProcessImageNameW", w.BOOL, w.HANDLE, w.DWORD,
                          w.LPWSTR, ctypes.POINTER(w.DWORD))
        self._handle = open_process(0x00101000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
        if not self._handle:
            raise WindowsProbeError("Der aktivierte Fixture-Prozess konnte nicht gelesen werden.")
        try:
            length = w.DWORD()
            if identity(self._handle, ctypes.byref(length), None) != 122 or not 1 < length.value <= 256:
                raise WindowsProbeError("Der aktivierte Prozess besitzt keine passende Paketidentität.")
            name = ctypes.create_unicode_buffer(length.value)
            if identity(self._handle, ctypes.byref(length), name) != 0 or name.value != package_full_name:
                raise WindowsProbeError("Der aktivierte Prozess gehört nicht zur registrierten Fixture-Generation.")
            image = ctypes.create_unicode_buffer(32768)
            length = w.DWORD(len(image))
            if (not image_path(self._handle, 0, image, ctypes.byref(length))
                    or Path(image.value).name.casefold() != executable.casefold()):
                raise WindowsProbeError("Der aktivierte Paketprozess passt nicht zur Manifest-Shell.")
            self.package_root = Path(image.value).parent
        except BaseException:
            self.release()
            raise

    def closed(self) -> bool:
        return self._wait(self._handle, 0) == 0

    def request_close(self) -> bool:
        if self.closed():
            return True
        user = ctypes.WinDLL("user32", use_last_error=True)
        proc_id = _api(user, "GetWindowThreadProcessId", w.DWORD, w.HWND, ctypes.POINTER(w.DWORD))
        visible = _api(user, "IsWindowVisible", w.BOOL, w.HWND)
        style = _api(user, "GetWindowLongW", w.LONG, w.HWND, ctypes.c_int)
        post = _api(user, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        callback = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        enum = _api(user, "EnumWindows", w.BOOL, callback, w.LPARAM)
        sent = False

        @callback
        def find(hwnd, _):
            pid = w.DWORD()
            proc_id(hwnd, ctypes.byref(pid))
            nonlocal sent
            # The window library keeps an internal tool window that counts as visible. Closing it would hang the app.
            tool_window = style(hwnd, -20) & 0x80  # GWL_EXSTYLE, WS_EX_TOOLWINDOW
            if pid.value == self.pid and visible(hwnd) and not tool_window and not self.closed():
                sent = bool(post(hwnd, 0x0010, 0, 0)) or sent
            return True

        enum(find, 0)
        return sent or self.closed()

    def release(self) -> None:
        self._close(self._handle)
