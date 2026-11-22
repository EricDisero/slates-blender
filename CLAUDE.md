# slates-blender: Claude code notes

Blender 5.1+ add-on, GPL-3.0-or-later. Opens a localhost execution bridge, ships Blender's documentation, and renders the blocking pass. Everything else lives in `slates-mcp`. Status: live; users install it through a static extension repository. The workspace parent's `CLAUDE.md` holds the GPL-boundary, protocol-change, commit and `npm run dev` rules.

## Commands

```bash
python scripts/build.py                 # builds dist/ (one zip) and prints the remaining release commands
python -m compileall -q slates_blender  # syntax check
python tests/port_fallback.py           # asserts the bridge never binds an occupied port; must stay green
python tests/bridge_security.py         # asserts nothing runs without the token; must stay green
python tests/previs_check.py            # deferred scene restoration and unique output directories
python tests/serve_stub.py              # harness, not assertions: serves the real bridge for 30s against a stubbed bpy
```

`serve_stub.py` serves `bridge/server.py` with no Blender, so the Node client (`slates-mcp/packages/shared/dist/clients/blender.js`) can exercise framing, the JSON envelope and error paths. `--legacy` serves it unguarded, like an add-on from before the token.

## Layout

```
slates-blender/
├── blender_manifest.toml     extension manifest (id, version, wheels, version floor)
├── wheels/docutils-*.whl     required by the RST parser
├── scripts/build.py          zips the extension (hoists slates_blender/* to root)
├── tests/                    bridge and previs checks, plus the bridge stub
└── slates_blender/
    ├── __init__.py           registration, panel, operators, port binding
    ├── bridge_auth.py        the token and signed requests, in front of bridge/
    ├── previs.py             the deliverable: scene-camera render to mp4
    ├── scene.py              scene, camera and collection summary
    ├── docs.py               API lookup and full-text search over data/
    ├── bridge/               VENDORED (Blender Authors, GPL-3.0)
    ├── rst/                  VENDORED RST readers
    └── data/                 Blender 5.1 API reference and manual as .rst
```

## Rules

- **Never edit `bridge/` or `rst/` beyond import rewrites.** They are vendored from Blender Lab's `blender_mcp` at a pinned revision; divergence means we own a socket protocol we did not write and cannot pull fixes for. Record every change to them in `NOTICE.md`.
- **Nothing runs without the bridge token.** The bridge runs arbitrary Python as the user, so `bridge_auth.py` guards its one request entry point and `start_bridge` closes the socket if it cannot arm it. Never add a path around it. Format: `docs/bridge-protocol.md`.
- **The add-on is a dumb executor.** No model choice, no prompts, no credit logic, no project state, and no Slates business logic imported into this package. Anything that would need a plugin reinstall to change belongs in `slates-mcp`.
- **`blender_version_min` tracks the bundled docs.** The corpus under `data/` is Blender 5.1; if you refresh the docs, move the floor with them. Mismatched docs are worse than none, because wrong-but-plausible signatures read as authoritative.
- **Snapshot and restore everything a `bpy` call touches** (`_snapshot` and `_restore` in `previs.py`). It runs inside the user's live .blend, and a leftover engine or format corrupts their next hand render. `_snapshot` copies array properties, because an RNA array is a live proxy into Blender's memory.
- **Render from the scene camera with `render.render`.** Invoke it on the interactive bridge path and restore the snapshot after Blender releases the scene, even if the client disconnected or timed out.
- **Pin the whole Workbench shading block** (`_PREVIS_SHADING`) with the engine, so the render never rides on unseen scene values.
- **Never guess the render output filename.** Render into an exclusive directory and discover what landed (`_newest_video_in`).
- **Feature-detect, never branch on Blender version** (`_select_video_output`, `_apply_ffmpeg`, `scene._action_fcurves`). A property missing from the API reference: check the manual, then the running Blender.
- **Keyframe seconds are `(frame - scene.frame_start) / fps`**: the first rendered frame is t=0.
- **Main thread only.** `bpy` is not thread-safe: the bridge marshals onto Blender's timer, and no thread here may touch `bpy.data` or `bpy.ops`.
- **Probe a port before binding it** (`_port_is_free`). On Windows `SO_REUSEADDR` lets a second listener bind, so a working `bind()` proves nothing.
- **A build is not a release, and a subscribed user is not auto-updated.** The extension repository URL can never move, and no copy anywhere may say the add-on updates itself.

## Read when

| Situation | Read |
|---|---|
| Changing `render_blocking`, shading pins, video output, keyframe timing, or anything a Blender release may move | [`docs/previs-render-rules.md`](docs/previs-render-rules.md) |
| Changing what the bridge accepts or returns, an agent helper, or port binding | [`docs/bridge-protocol.md`](docs/bridge-protocol.md) |
| Any release, or any copy about how the add-on updates | [`docs/releasing.md`](docs/releasing.md) |
