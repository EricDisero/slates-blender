# Bridge protocol

The wire protocol the add-on speaks, how deferred replies work, how to add a helper the agent can call, and how the port is bound. Read before changing what the bridge accepts or returns, adding a helper, or touching port binding.

The client is `slates-mcp/packages/shared/src/clients/blender.ts`, and it probes ports 9876-9879 in the same order the add-on binds them. A protocol change is a two-repo edit (the workspace parent's `CLAUDE.md` states the rule).

---

## Vendored bridge files

`bridge/server.py` is the non-blocking TCP server (NUL-delimited JSON). `bridge/execute.py` is the `bpy.app.timers` poll callback that runs the code on Blender's main thread. `capture.py`, `sandbox.py` and `deferred.py` are the stdout/stderr capture, the weak sandbox (`sandbox.py` says itself that it is guidance, not a boundary) and the deferred-reply holder. All of `bridge/` is vendored; the rule against editing it is in `CLAUDE.md`.

## Wire format

One request per connection, NUL-delimited JSON. Two exchanges make a call:

```
-> {"type":"hello","nonce":"<client nonce, 32 hex>"}\0
<- {"status":"ok","nonce":"<server nonce>","proof":"<mac>"}\0

-> {"type":"execute_sealed","nonce":"<server nonce>","payload":"<upstream request>","mac":"<mac>"}\0
<- {"status":"ok","result":{"sealed":"<upstream reply>","mac":"<mac>"}}\0
```

The upstream request and reply are unchanged, carried as strings so both sides sign the same bytes:

```
{"type":"execute","code":"...","strict_json":false}
{"status":"ok","result":{...},"stdout":"...","stderr":"..."}
{"status":"error","message":"<traceback>"}
```

A `mac` is HMAC-SHA256, in hex, of `<label>\0<nonce>\0<body>`, keyed with the token as its hex text:

| Message | Label | Nonce | Body |
|---|---|---|---|
| The hello's `proof` | `hello` | client nonce | server nonce |
| The request's `mac` | `request` | server nonce | `payload` |
| The reply's `mac` | `reply` | server nonce | `sealed` |

`bridge_auth.arm` writes a new 256-bit token to `~/.slates/blender-bridge-<port>.token` (owner-only; on Windows the file's own ACL grants the current user and inherits nothing) each time the bridge binds, and `disarm` removes it. The token never crosses the socket, so a process squatting on a bridge port learns nothing it can replay. A client reads the file for the port it is on, verifies the proof before it sends any code, and throws away any reply it cannot verify, error or not, so a listener without the token can neither run code nor speak to the agent. A server nonce works once.

**Versions meet on the first message.** A client older than this sends a bare `execute` and gets a `status:error` telling the user to update Slates. A newer client's `hello` reaches an older add-on as an unknown type, and the client tells the user to update the add-on, having sent no code. A later incompatible change takes a new type name for the same reason.

**The guard lives outside `bridge/`.** `bridge_auth.install` replaces `server._execute_code_from_request`, which both service paths read as a module global, so the vendored files stay byte-identical. If upstream renames that function, `tests/bridge_security.py` goes red.

Executed code must assign a dict to `result`. `strict_json:false` means a stray Blender object comes back as its repr rather than failing the call; the agent can correct itself from a repr, not from a serialization error.

## Deferred replies

Deferred replies are part of the protocol, not an extension of it. Code that starts a background job (a render) assigns a callable to `check_is_finished` instead of `result`. The bridge then keeps the socket open, polls that callable on its own timer, and finally sends the same `{"status":"ok","result":...}` envelope, so the client sees one request and one reply either way and needs no special case. `bridge_auth` wraps the callable so the deferred reply is sealed the same way. Whatever the callable returns becomes `result`; returning `None` means "still going". This is upstream's convention (`bridge/deferred.py`), and `slates_blender_render_blocking` is the op that uses it.

## Adding a helper the agent can call

Put it in `previs.py`, `scene.py` or `docs.py`, then reach it from an op with `_mod("previs").your_function(...)`. The client's prelude resolves the add-on package out of `sys.modules` by suffix, because extensions are imported as `bl_ext.<repo>.slates_blender` and the repo segment depends on where the user installed from, so the name cannot be hardcoded.

## Binding the port

`bind()` failing is not how you learn a port is taken: probe it first. `bridge/server.py` sets `SO_REUSEADDR` (vendored, not ours to change). On Linux and macOS that only permits rebinding a `TIME_WAIT` socket, so a live listener still makes `bind` raise. On Windows it lets a second process bind a port another process is already listening on: verified 2026-08-28, two listeners on 127.0.0.1:9876, no error. `start_bridge`'s walk-forward therefore never fired: a second Blender bound 9876 too, and the MCP client (which probes 9876 first) drove whichever one Windows routed to, a render into the wrong .blend, silently. `_port_is_free` binds a plain optionless socket first, which is refused everywhere. `tests/port_fallback.py` locks it, and the same asymmetry applies to any future listener here.
