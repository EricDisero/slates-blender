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
ruff check .                            # lint; vendored dirs excluded by ruff.toml
```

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
    └── data/                 VENDORED Blender 5.1 API reference and manual as .rst
```

## Rules

- **Never edit `bridge/` or `rst/` beyond import rewrites and the `bridge/__init__.py` facade.** They are vendored from Blender Lab's `blender_mcp` at a pinned revision; divergence means we own a socket protocol we did not write and cannot pull fixes for. Record every change to them, and to `data/`, in `NOTICE.md`.
- **Nothing runs without the bridge token.** The bridge runs arbitrary Python as the user, so `bridge_auth.py` guards its one request entry point and `start_bridge` closes the socket if it cannot arm it. Never add a path around it. Format: `docs/bridge-protocol.md`.
- **The add-on is a dumb executor.** No model choice, no prompts, no credit logic, no project state, and no Slates business logic imported into this package. Anything that would need a plugin reinstall to change belongs in `slates-mcp`.
- **`blender_version_min` tracks the bundled docs.** The corpus under `data/` is Blender 5.1; if you refresh it, record that in `NOTICE.md` and move the floor in both `blender_version_min` (manifest) and `BLENDER_MIN_VERSION` in `slates-web/src/app/lib/blender.ts`.
- **Main thread only.** `bpy` is not thread-safe: the bridge marshals onto Blender's timer, and no thread here may touch `bpy.data` or `bpy.ops`.
- **A build is not a release, and a subscribed user is not auto-updated.** The extension repository URL can never move, and no copy anywhere may say the add-on updates itself.

## Read when

| Situation | Read |
|---|---|
| Editing `previs.py` or `scene.py`: snapshot/restore, render invocation, shading pins, output files, version feature-detection, keyframe timing | [`docs/previs-render-rules.md`](docs/previs-render-rules.md) |
| Changing what the bridge accepts or returns, an agent helper, or port binding | [`docs/bridge-protocol.md`](docs/bridge-protocol.md) |
| Any release, or any copy about how the add-on updates | [`docs/releasing.md`](docs/releasing.md) |
