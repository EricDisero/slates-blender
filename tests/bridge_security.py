#!/usr/bin/env python
# SPDX-FileCopyrightText: 2026 Slates
# SPDX-License-Identifier: GPL-3.0-or-later

"""Prove the bridge runs nothing without the token, over a real socket.

Drives the real vendored server through `bridge_auth`, against a stubbed `bpy`,
with HOME in a temp folder so no real `~/.slates` is touched. "Ran" is measured
by a marker file the submitted code writes, never by reading the reply.

The Node side of the handshake is `slates-mcp/scripts/blender-bridge-check.mjs`,
and `CLAUDE.md` shows how to run the real client against `serve_stub.py`.

Usage:  python tests/bridge_security.py
"""

from __future__ import annotations

import getpass
import hashlib
import hmac
import json
import os
import pathlib
import secrets
import socket
import stat
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from serve_stub import install_bpy_stub  # noqa: E402

PORT = 9871  # Outside 9876-9879, so a running Blender cannot collide with this test.
failures: list[str] = []


def check(condition: bool, message: str) -> None:
    print(f"  [{'ok' if condition else 'FAIL'}] {message}")
    if not condition:
        failures.append(message)


def check_windows_acl(path: pathlib.Path) -> None:
    """Read the file's ACL with Windows' own tool, not the code that set it."""
    listing = subprocess.run(["icacls", str(path)], capture_output=True, text=True, check=True).stdout
    entries = [line for line in listing.replace(str(path), "").splitlines() if ":(" in line]
    only = entries[0].strip().lower() if len(entries) == 1 else ""
    check(
        only.endswith(f"\\{getpass.getuser().lower()}:(f)"),
        f"the token file grants the current user alone, nothing inherited: {entries}",
    )


def main() -> int:
    home = tempfile.mkdtemp(prefix="slates-bridge-")
    os.environ["HOME"] = home
    os.environ["USERPROFILE"] = home
    marker = os.path.join(home, "ran.txt")

    install_bpy_stub()
    import slates_blender as addon
    from slates_blender import bridge_auth, previs
    from slates_blender.bridge import server

    def exchange(message: dict[str, object], *, wait: float = 3.0, each_tick=None) -> dict:
        """One request on its own connection, servicing the server as Blender's timer would."""
        client = socket.create_connection(("127.0.0.1", PORT))
        client.setblocking(False)
        client.sendall(json.dumps(message).encode("utf-8") + b"\0")
        buffer = b""
        deadline = time.monotonic() + wait
        try:
            while time.monotonic() < deadline:
                server.poll()
                if each_tick:
                    each_tick()
                try:
                    chunk = client.recv(65536)
                except BlockingIOError:
                    time.sleep(0.005)
                    continue
                buffer += chunk
                if not chunk or b"\0" in buffer:
                    break
        finally:
            client.close()
        return json.loads(buffer.split(b"\0")[0]) if b"\0" in buffer else {"status": "no reply"}

    def token() -> str:
        return bridge_auth.token_path(PORT).read_text(encoding="ascii")

    def mac(secret: str, label: str, nonce: str, body: str) -> str:
        return hmac.new(secret.encode(), f"{label}\0{nonce}\0{body}".encode(), hashlib.sha256).hexdigest()

    def hello() -> str:
        client_nonce = secrets.token_hex(16)
        reply = exchange({"type": "hello", "nonce": client_nonce})
        assert reply.get("proof") == mac(token(), "hello", client_nonce, reply["nonce"]), reply
        return reply["nonce"]

    def signed(nonce: str, code: str, *, secret: str | None = None, signed_code: str | None = None) -> dict:
        payload = json.dumps({"type": "execute", "code": code, "strict_json": False})
        covered = payload if signed_code is None else json.dumps(
            {"type": "execute", "code": signed_code, "strict_json": False}
        )
        return {
            "type": "execute_sealed",
            "nonce": nonce,
            "payload": payload,
            "mac": mac(secret or token(), "request", nonce, covered),
        }

    def unsealed(reply: dict, nonce: str) -> dict:
        seal = reply["result"]
        assert seal["mac"] == mac(token(), "reply", nonce, seal["sealed"]), "reply MAC"
        return json.loads(seal["sealed"])

    plant = f"open({marker!r}, 'a').write('x')\nresult = {{'ok': True}}\n"

    def ran() -> int:
        return len(open(marker).read()) if os.path.exists(marker) else 0

    # The guard refuses even before a token exists.
    bridge_auth.install()
    server.start("127.0.0.1", PORT)
    reply = exchange({"type": "execute", "code": plant, "strict_json": False})
    check(ran() == 0 and reply["status"] == "error", "a bridge with no token runs nothing")
    server.stop()

    bridge_auth.arm(PORT)
    server.start("127.0.0.1", PORT)

    path = bridge_auth.token_path(PORT)
    check(path.is_file() and len(token()) == 64, "arming writes a 256-bit token file")
    if os.name == "posix":
        check(stat.S_IMODE(path.stat().st_mode) == 0o600, "the token file is owner-only")
        check(stat.S_IMODE(path.parent.stat().st_mode) == 0o700, "a folder this creates is owner-only")
    else:
        check_windows_acl(path)

    # F1: the attack the audit wrote down, verbatim.
    reply = exchange({"type": "execute", "code": plant, "strict_json": False})
    check(ran() == 0, "an unsigned execute runs nothing")
    check("too old" in reply.get("message", "") and "Update Slates" in reply["message"], "an older client is told to update")
    check("too old" not in json.dumps(exchange({"type": "nonsense"})), "another request type is not told to update")

    nonce = hello()
    reply = exchange(signed(nonce, plant, secret="0" * 64))
    check(ran() == 0 and reply["status"] == "error", "the wrong token runs nothing")
    reply = exchange(signed(nonce, plant, signed_code="result = {}"))
    check(ran() == 0 and reply["status"] == "error", "a MAC over other code runs nothing")

    reply = exchange(signed(nonce, plant))
    check(ran() == 1 and unsealed(reply, nonce)["result"] == {"ok": True}, "a signed request runs, and a failed attempt did not burn its nonce")
    reply = exchange(signed(nonce, plant))
    check(ran() == 1 and reply["status"] == "error", "a replayed request runs nothing")

    nonce = hello()
    reply = unsealed(exchange(signed(nonce, "print('out')\nraise ValueError('boom')")), nonce)
    check(reply["status"] == "error" and "boom" in reply["message"] and reply["stdout"].strip() == "out", "a Python error comes back sealed, with its stdout")

    # The deferred path: `bridge/deferred.py` sends this one, long after the request.
    import bpy

    bpy.app._jobs.add("RENDER")
    bpy.app.finish_render = lambda: {"filePath": "/renders/a.mp4"}
    nonce = hello()
    code = (
        "import bpy\n"
        "print('started')\n"
        "def check_is_finished():\n"
        "    return None if bpy.app.is_job_running('RENDER') else bpy.app.finish_render()\n"
    )
    ticks = {"left": 5}

    def end_render() -> None:
        ticks["left"] -= 1
        if ticks["left"] == 0:
            bpy.app._jobs.clear()

    reply = unsealed(exchange(signed(nonce, code), each_tick=end_render), nonce)
    check(reply.get("result") == {"filePath": "/renders/a.mp4"}, "a deferred reply is sealed too")
    check(reply.get("stdout", "").strip() == "started", "a deferred reply keeps what the code printed")

    bpy.app._jobs.add("RENDER")
    bpy.app.finish_render = lambda: 1 / 0
    nonce = hello()
    ticks["left"] = 3
    reply = unsealed(exchange(signed(nonce, code), each_tick=end_render), nonce)
    check(reply["status"] == "error" and "ZeroDivisionError" in reply["message"], "a deferred job that throws is sealed too")

    # The open-nonce store stays bounded under a flood of hellos.
    for _ in range(100):
        exchange({"type": "hello", "nonce": secrets.token_hex(16)})
    check(len(bridge_auth._open_nonces) == bridge_auth._MAX_OPEN_NONCES, "a hello flood cannot grow the nonce store")

    # A reinstall must not stack guards, or the stale one would refuse everything.
    inner = server._execute_code_from_request.__wrapped__
    bridge_auth.install()
    check(server._execute_code_from_request.__wrapped__ is inner, "installing twice leaves one guard")

    first = token()
    server.stop()
    bridge_auth.disarm(PORT)
    check(not path.exists(), "disarming withdraws the token file")

    path.parent.mkdir(exist_ok=True)
    path.write_text("stale", encoding="ascii")
    bridge_auth.arm(PORT)
    check(token() not in (first, "stale"), "every bind mints a new token, over any stale file")
    if os.name != "posix":
        check_windows_acl(path)
    bridge_auth.disarm(PORT)

    # A bind that fails leaves the token of whichever Blender holds the port. Nothing binds
    # here, so a running Blender on the real ports cannot collide with this.
    real_start, real_free = addon.bridge.start, addon._port_is_free
    addon._port_is_free = lambda port: None

    def refuse_bind(host: str, port: int) -> None:
        raise OSError("address in use")

    live = bridge_auth.token_path(addon.DEFAULT_PORT)
    live.write_text("the other Blender's", encoding="ascii")
    addon.bridge.start = refuse_bind
    try:
        addon.start_bridge()
    except RuntimeError:
        pass
    check(live.read_text(encoding="ascii") == "the other Blender's", "a failed bind leaves a live token alone")
    live.unlink()

    # The order: the guard is up before the bind, and the token lands after it.
    seen: dict[str, bool] = {}

    def note_bind(host: str, port: int) -> None:
        seen["guarded"] = hasattr(server._execute_code_from_request, "__wrapped__")
        seen["token_written"] = bridge_auth.token_path(port).exists()

    addon.bridge.start = note_bind
    addon.start_bridge()
    check(seen == {"guarded": True, "token_written": False}, "the guard goes up before the bind, the token after it")
    check(bridge_auth.token_path(addon.DEFAULT_PORT).exists(), "and a bind that succeeds publishes the token")
    addon.stop_bridge()
    addon.bridge.start, addon._port_is_free = real_start, real_free

    # With no way to publish a token, the bridge stays shut.
    os.environ["HOME"] = os.environ["USERPROFILE"] = marker  # A file, so `.slates` cannot be made under it.
    open(marker, "a").close()
    try:
        addon.start_bridge()
        check(False, "an unwritable token leaves the bridge shut")
    except RuntimeError as error:
        check("token" in str(error) and not addon.bridge.is_running(), "an unwritable token leaves the bridge shut")
    os.environ["HOME"] = os.environ["USERPROFILE"] = home

    # F10: the stem cannot leave the exclusive render directory. Checked before any
    # scene access, so the stubbed `bpy` is enough to reach it.
    for basename in ("../../evil", "..\\evil", "a/b", "/abs", "C:\\x", "//blend", "a#", "a.b", ""):
        try:
            previs.render_blocking(basename=basename)
            check(False, f"basename {basename!r} is refused")
        except previs.PrevisError:
            check(True, f"basename {basename!r} is refused")
        except AttributeError:
            check(False, f"basename {basename!r} is refused before the render")

    print("")
    if failures:
        print(f"{len(failures)} FAILURE(S) - the bridge can be used without its token")
        return 1
    print("BRIDGE AUTH HOLDS - nothing runs without the token, and every reply is sealed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
