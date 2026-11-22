# SPDX-FileCopyrightText: 2026 Slates
# SPDX-License-Identifier: GPL-3.0-or-later

"""Exercise previs against the bridge's bpy stub and real socket teardown."""

import socket
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from serve_stub import ROOT, install_bpy_stub

sys.path.insert(0, ROOT)
install_bpy_stub()

from slates_blender import previs  # noqa: E402 - needs the installed bpy stub
from slates_blender.bridge import deferred  # noqa: E402


class PrevisCheck(unittest.TestCase):
    def setUp(self):
        self.render = SimpleNamespace(
            engine="CYCLES", filepath="original", fps=30, fps_base=1.001,
            resolution_x=640, resolution_y=480, resolution_percentage=50,
            use_file_extension=False, use_overwrite=False,
            image_settings=SimpleNamespace(media_type="IMAGE", file_format="PNG"),
            ffmpeg=SimpleNamespace(codec="original"),
        )
        self.scene = SimpleNamespace(
            camera=SimpleNamespace(name="Camera"), frame_start=5, frame_end=10,
            render=self.render,
        )
        self.timers = []
        self.bpy = SimpleNamespace(
            context=SimpleNamespace(scene=self.scene),
            path=SimpleNamespace(abspath=str),
            app=SimpleNamespace(
                timers=SimpleNamespace(register=lambda callback, **_: self.timers.append(callback)),
                is_job_running=lambda job: self.running and job == "RENDER",
            ),
            ops=SimpleNamespace(render=SimpleNamespace(render=self.render_video)),
        )
        self.running = False
        self.addCleanup(deferred.close_all)
        self.enterContext(patch.object(previs, "bpy", self.bpy))
        self.output = Path(self.enterContext(TemporaryDirectory())) / "previs"

    def render_video(self, *args, **_):
        if args == ("INVOKE_DEFAULT",):
            return {"RUNNING_MODAL"}
        path = Path(self.render.filepath + "0005-0010.mp4")
        path.write_text(str(path.parent), encoding="utf-8")
        return {"FINISHED"}

    def test_restores_scene_after_client_leaves(self):
        for timeout in (False, True):
            with self.subTest(timeout=timeout), patch.object(previs, "_restore", wraps=previs._restore) as restore:
                checker = previs.render_blocking(output_dir=self.output, frame_start=7, defer=True)
                server, client = socket.socketpair()
                with server, client:
                    server.setblocking(False)
                    with patch.object(deferred, "_DEFERRED_TIMEOUT", -1 if timeout else 3600):
                        deferred.add(server, checker, True, "", "")
                    (cleanup,) = self.timers
                    self.assertIsNotNone(cleanup())  # The job has yet to start.
                    self.running = True
                    self.assertIsNotNone(cleanup())
                    if not timeout:
                        client.close()
                    self.assertTrue(deferred.poll())
                    self.assertFalse(deferred.has_pending())
                    restore.assert_not_called()
                    self.assertEqual(self.scene.frame_start, 7)
                    self.assertEqual(self.render.engine, previs._PREVIS_ENGINE)

                    self.running = False
                    self.assertIsNone(cleanup())
                    self.timers.remove(cleanup)  # Blender unregisters timers that return None.
                    restore.assert_called_once()
                    self.assertEqual(self.scene.frame_start, 5)
                    self.assertEqual(self.render.engine, "CYCLES")
                    self.assertEqual(self.render.filepath, "original")
                    self.assertEqual(self.render.image_settings.media_type, "IMAGE")

    def test_same_second_renders_have_exclusive_output_directories(self):
        with patch.object(previs.time, "time", return_value=1_700_000_000):
            first = Path(previs.render_blocking(output_dir=self.output, defer=False)["filePath"])
            second = Path(previs.render_blocking(output_dir=self.output, defer=False)["filePath"])

        self.assertNotEqual(first.parent, second.parent)
        for path in (first, second):
            self.assertEqual(path.parent.parent, self.output)
            self.assertEqual(path.read_text(encoding="utf-8"), str(path.parent))


if __name__ == "__main__":
    unittest.main()
