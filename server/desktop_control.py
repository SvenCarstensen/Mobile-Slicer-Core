"""Private JSON-lines channel between the local controller and slicer service."""

from contextlib import contextmanager, ExitStack
from datetime import datetime
import locale
import os
import re
import secrets
import sys

import desktop_login
from protocol import RequestError, decode_json, encode_json

MAX_LINE_BYTES = 65536
MAX_ENDPOINTS = 64
HANDLE = re.compile(r"[0-9a-f]{32}\Z")
TEST_ADDRESS = "192.168.254.1"
TEST_PEER = "192.168.254.2"
FIELDS = {
    "status": {"op"},
    "approve": {"op", "id"},
    "deny": {"op", "id"},
    "revoke": {"op", "id"},
    "login": {"op", "enabled"},
    "stop": {"op"},
}


def _command(line):
    request = decode_json(line)
    if not isinstance(request, dict):
        raise ValueError("Invalid control command.")
    operation = request.get("op")
    if not isinstance(operation, str) or request.keys() != FIELDS.get(operation):
        raise ValueError("Invalid control command.")
    if "id" in request and (not isinstance(request["id"], str) or not HANDLE.fullmatch(request["id"])):
        raise ValueError("Invalid control handle.")
    if "enabled" in request and type(request["enabled"]) is not bool:
        raise ValueError("Invalid login setting.")
    return request


def _updated_handles(records, previous):
    return {key: previous[key] if key in previous else secrets.token_hex(16) for key in records}


def _resolve_handle(handles, requested):
    return next((private for private, handle in handles.items() if handle == requested), None)


class Control:
    def __init__(self, runtime, *, synthetic=False):
        self.runtime = runtime
        self.synthetic = synthetic
        self.request_ids = {}
        self.device_ids = {}
        if synthetic:
            runtime.pairings.start(TEST_PEER)

    def apply(self, command):
        operation = command["op"]
        pairings = self.runtime.pairings
        if operation in {"approve", "deny"}:
            identifier = _resolve_handle(self.request_ids, command["id"])
            if identifier is not None:
                approved = operation == "approve"
                pairings.decide(identifier, approved)
                if approved and self.synthetic:
                    try:
                        # Simulate redemption only after the local controller confirms a pairing.
                        pairings.poll(identifier)
                    except (OSError, RequestError):
                        return "save"
        elif operation == "revoke":
            identifier = _resolve_handle(self.device_ids, command["id"])
            if identifier is not None:
                try:
                    pairings.revoke(identifier)
                except OSError:
                    return "save"
        elif operation == "login":
            if self.synthetic:
                return "login"
            try:
                desktop_login.configure(command["enabled"])
            except (OSError, RuntimeError, ValueError):
                return "login"
        return None

    def snapshot(self, error):
        runtime = self.runtime
        discovery = runtime.discovery
        if self.synthetic:
            addresses = (TEST_ADDRESS,)
        else:
            addresses = () if discovery is None else discovery.addresses[:MAX_ENDPOINTS]
        progress = runtime.progress()
        requests = runtime.pairings.requests()
        devices = runtime.pairings.paired()
        self.request_ids = _updated_handles((key for key, _, _ in requests), self.request_ids)
        self.device_ids = _updated_handles((key for key, _ in devices), self.device_ids)
        login_available = login_enabled = False
        if not self.synthetic:
            try:
                login_available = desktop_login.available()
                login_enabled = login_available and desktop_login.enabled()
            except OSError:
                login_available = login_enabled = False
        return {
            "name": runtime.name,
            "advertised": discovery is not None and discovery.advertised,
            "progress": None if progress is None else round(progress * 100),
            "endpoints": [{"address": address, "uri": runtime.pairing_uri(address)} for address in addresses],
            "requests": [{"id": self.request_ids[key], "address": address, "code": code}
                         for key, code, address in requests],
            "devices": [{"id": self.device_ids[key], "address": device.address,
                         "paired_at": datetime.fromtimestamp(device.paired_at).strftime("%x %H:%M")}
                        for key, device in devices],
            "login": login_enabled,
            "login_available": login_available,
            "error": error,
        }


def _binary_standard_stream(stack, stream, handle_id, mode):
    if stream is not None:
        return stream.buffer
    if os.name == "nt":
        # The windowed Windows bootloader may leave Python's standard streams unset.
        import ctypes
        from ctypes import wintypes
        import msvcrt

        handle_for = ctypes.WinDLL("kernel32").GetStdHandle
        handle_for.argtypes = [wintypes.DWORD]
        handle_for.restype = wintypes.HANDLE
        handle = handle_for(handle_id)
        if handle and handle != wintypes.HANDLE(-1).value:
            access = os.O_RDONLY if mode == "rb" else os.O_WRONLY
            descriptor = msvcrt.open_osfhandle(handle, access | os.O_BINARY | os.O_NOINHERIT)
            return stack.enter_context(os.fdopen(descriptor, mode))
    raise RuntimeError("Private helper control pipes are unavailable.")


@contextmanager
def standard_streams():
    with ExitStack() as stack:
        stdin = _binary_standard_stream(stack, sys.stdin, -10, "rb")
        stdout = _binary_standard_stream(stack, sys.stdout, -11, "wb")
        yield stdin, stdout


def serve(runtime, stdin, stdout, *, synthetic=False):
    try:
        locale.setlocale(locale.LC_TIME, "")
    except locale.Error:
        pass
    control = Control(runtime, synthetic=synthetic)
    while True:
        try:
            line = stdin.readline(MAX_LINE_BYTES + 1)
        except OSError:
            return 0
        if not line:
            return 0
        if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
            return 1
        try:
            command = _command(line)
        except (ValueError, RecursionError):
            return 1
        if command["op"] == "stop":
            return 0
        error = control.apply(command)
        response = encode_json(control.snapshot(error)) + b"\n"
        if len(response) > MAX_LINE_BYTES:
            return 1
        try:
            stdout.write(response)
            stdout.flush()
        except OSError:
            return 0
