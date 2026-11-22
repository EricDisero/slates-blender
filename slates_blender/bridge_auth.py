# SPDX-FileCopyrightText: 2026 Slates
# SPDX-License-Identifier: GPL-3.0-or-later

"""Who may run Python through the bridge, and proof of who answered.

The vendored server executes whatever reaches it, so any local process could run
code as this user. Each time the bridge binds, a random token goes into an
owner-only file, ``~/.slates/blender-bridge-<port>.token``, that the MCP client
reads. The token itself never crosses the socket: both sides prove they hold it
with an HMAC, so a process squatting on a bridge port learns nothing it can
replay, and a client can refuse a listener that is not this add-on. The wire
format is in ``docs/bridge-protocol.md``.

This sits OUTSIDE ``bridge/`` on purpose. ``bridge/`` stays byte-for-byte
upstream (``CLAUDE.md``); ``install`` replaces the server's one request entry
point at runtime, and the bytes reaching upstream's parser are exactly the bytes
the client signed.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import traceback
from collections import deque
from collections.abc import Callable
from pathlib import Path

from .bridge import server

# Enough for a burst from several agents. An unused nonce is worthless without
# the token, so it needs no expiry, only a bound.
_MAX_OPEN_NONCES = 32
_NONCE_RE = re.compile(r"[0-9a-f]{32}")

CLIENT_TOO_OLD_MESSAGE = (
    "This Slates add-on only accepts signed requests, and the Slates client that "
    "sent this one is too old to sign them. Update Slates: the desktop app, or "
    "`npm i -g @slatesvideo/cli@latest` for the CLI, then fully quit and reopen "
    "your MCP client."
)
_NOT_AUTHORIZED_MESSAGE = (
    "Refused: this request is not signed with the token for this bridge."
)

_token: str | None = None
_open_nonces: deque[str] = deque(maxlen=_MAX_OPEN_NONCES)


def token_path(port: int) -> Path:
    return Path.home() / ".slates" / f"blender-bridge-{port}.token"


def _mac(label: str, nonce: str, body: str) -> str:
    message = "\0".join((label, nonce, body)).encode("utf-8", "surrogatepass")
    return hmac.new(_token.encode("ascii"), message, "sha256").hexdigest()


def _refused(message: str) -> tuple[server._ExecResult, bool]:
    return server._ExecResult({"status": "error", "message": message}), False


def _sealed(nonce: str, response: dict[str, object]) -> dict[str, object]:
    """*response* with a MAC the client checks, so a forged reply is refused.

    ``default=repr`` matches what the vendored server does for a non-strict
    result, and a deferred render's dict arrives here unconverted.
    """
    body = json.dumps(response, default=repr)
    return {"sealed": body, "mac": _mac("reply", nonce, body)}


def _sealed_check(
    check_fn: Callable[[], dict[str, object] | None],
    nonce: str,
    output: dict[str, object],
) -> Callable[[], dict[str, object] | None]:
    """Seal a deferred job's reply, which ``bridge/deferred.py`` sends later."""

    def check() -> dict[str, object] | None:
        try:
            result = check_fn()
        except Exception:  # noqa: BLE001 - seal errors from the deferred job
            return _sealed(
                nonce, {"status": "error", "message": traceback.format_exc(), **output}
            )
        if result is None:
            return None
        return _sealed(nonce, {"status": "ok", "result": result, **output})

    return check


def _hello(request: dict[str, object]) -> tuple[server._ExecResult, bool]:
    client_nonce = request.get("nonce")
    if not isinstance(client_nonce, str) or not _NONCE_RE.fullmatch(client_nonce):
        return _refused("A hello needs a 32-character hex nonce.")
    nonce = secrets.token_hex(16)
    _open_nonces.append(nonce)
    return server._ExecResult(
        {"status": "ok", "nonce": nonce, "proof": _mac("hello", client_nonce, nonce)}
    ), False


def _execute(
    request: dict[str, object],
    execute: Callable[[bytes], tuple[server._ExecResult, bool]],
) -> tuple[server._ExecResult, bool]:
    nonce, payload, mac = (request.get(k) for k in ("nonce", "payload", "mac"))
    if not all(isinstance(field, str) for field in (nonce, payload, mac)):
        return _refused(_NOT_AUTHORIZED_MESSAGE)
    # The MAC comes first: a request without the token must not burn a nonce.
    if not hmac.compare_digest(_mac("request", nonce, payload), mac):
        return _refused(_NOT_AUTHORIZED_MESSAGE)
    if nonce not in _open_nonces:
        return _refused("Refused: that nonce was already used or has expired.")
    _open_nonces.remove(nonce)

    try:
        result, strict_json = execute(payload.encode("utf-8"))
    except Exception:  # noqa: BLE001 - seal errors from the bridge executor
        message = traceback.format_exc()
        return server._ExecResult(
            {"status": "ok", "result": _sealed(nonce, {"status": "error", "message": message})}
        ), False

    if result.check_fn is None:
        return server._ExecResult(
            {"status": "ok", "result": _sealed(nonce, result.response)}
        ), strict_json
    output = {k: v for k, v in result.response.items() if k in ("stdout", "stderr")}
    return result._replace(
        check_fn=_sealed_check(result.check_fn, nonce, output)
    ), strict_json


def _guard(
    execute: Callable[[bytes], tuple[server._ExecResult, bool]],
) -> Callable[[bytes], tuple[server._ExecResult, bool]]:
    def guarded(data: bytes) -> tuple[server._ExecResult, bool]:
        if _token is None:
            return _refused("The bridge is not armed.")
        try:
            request = json.loads(data)
        except ValueError:
            return _refused("Refused: the request is not JSON.")
        if not isinstance(request, dict):
            return _refused("Refused: the request is not a JSON object.")
        kind = request.get("type")
        if kind == "hello":
            return _hello(request)
        if kind == "execute_sealed":
            return _execute(request, execute)
        if kind == "execute":
            return _refused(CLIENT_TOO_OLD_MESSAGE)
        return _refused(f"Unknown request type: {kind!r}")

    guarded.__wrapped__ = execute
    return guarded


def install() -> None:
    """Put the guard in front of the vendored server. Safe to repeat.

    ``server.py`` looks ``_execute_code_from_request`` up as a module global on
    every request, on both the interactive and the blocking path, so this one
    assignment covers both. ``__wrapped__`` keeps a reloaded add-on from stacking
    a second guard on a stale first one.
    """
    current = server._execute_code_from_request
    server._execute_code_from_request = _guard(getattr(current, "__wrapped__", current))


def _restrict_to_current_user(path: Path) -> None:
    """Windows: make the current user the only entry on *path*, nothing inherited.

    A file under the profile inherits the profile's ACL, which can name other
    principals (Codex's sandbox group has read). This calls advapi32 directly:
    ``icacls`` would start a process, and Blender would flash a console window.
    Raises ``OSError`` on failure.
    """
    # Windows-only names, so imported here: this module also loads on macOS and Linux.
    from ctypes import (
        POINTER,
        WinDLL,
        WinError,
        byref,
        c_void_p,
        cast,
        create_string_buffer,
        get_last_error,
        wintypes,
    )

    token_query, token_user = 0x0008, 1
    acl_revision, file_all_access = 2, 0x001F01FF
    se_file_object = 1
    dacl_security_information, protected_dacl = 0x00000004, 0x80000000
    insufficient_buffer = 122

    kernel32 = WinDLL("kernel32", use_last_error=True)
    advapi32 = WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, POINTER(wintypes.HANDLE)]
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, c_void_p, wintypes.DWORD, POINTER(wintypes.DWORD),
    ]
    advapi32.GetLengthSid.argtypes = [c_void_p]
    advapi32.GetLengthSid.restype = wintypes.DWORD
    advapi32.InitializeAcl.argtypes = [c_void_p, wintypes.DWORD, wintypes.DWORD]
    advapi32.AddAccessAllowedAce.argtypes = [c_void_p, wintypes.DWORD, wintypes.DWORD, c_void_p]
    advapi32.SetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD, c_void_p, c_void_p, c_void_p, c_void_p,
    ]
    advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD

    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), token_query, byref(token)):
        raise WinError(get_last_error())
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, token_user, None, 0, byref(size))
        if get_last_error() != insufficient_buffer:
            raise WinError(get_last_error())
        user = create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, token_user, user, size, byref(size)):
            raise WinError(get_last_error())
    finally:
        kernel32.CloseHandle(token)

    # TOKEN_USER opens with the SID's address, which points inside *user*.
    sid = cast(user, POINTER(c_void_p))[0]
    acl_size = 16 + advapi32.GetLengthSid(sid)  # The ACL header, the ACE header and mask, the SID.
    acl = create_string_buffer(acl_size)
    if not advapi32.InitializeAcl(acl, acl_size, acl_revision):
        raise WinError(get_last_error())
    if not advapi32.AddAccessAllowedAce(acl, acl_revision, file_all_access, sid):
        raise WinError(get_last_error())
    error = advapi32.SetNamedSecurityInfoW(
        str(path), se_file_object, dacl_security_information | protected_dacl, None, None, acl, None
    )
    if error:
        raise WinError(error)


def _write_token(path: Path, token: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    # A fresh file locked down before the token lands in it: a looser file
    # already at *path* is replaced, never rewritten. The mode does that on POSIX;
    # Windows ignores it, so its ACL is set by hand, and a rename keeps it.
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            if os.name == "nt":
                _restrict_to_current_user(temporary)
            handle.write(token)
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def arm(port: int) -> None:
    """Mint this bind's token and publish it. Call once *port* is bound.

    Only a bind that succeeded may touch the token file: another Blender racing
    for this port owns the live one. Until this returns the guard refuses
    everything, so nothing runs on the open socket.

    Raises ``OSError`` when the file cannot be written, and the caller must close
    the bridge then: with no token nothing could reach it, and an open bridge
    nobody can use only hides the cause.
    """
    global _token
    token = secrets.token_hex(32)
    _write_token(token_path(port), token)
    _token = token
    _open_nonces.clear()


def disarm(port: int) -> None:
    """Stop accepting anything and withdraw the token. A crash leaves the file,
    which is harmless: the next bind on that port replaces it."""
    global _token
    _token = None
    _open_nonces.clear()
    token_path(port).unlink(missing_ok=True)
