"""Tests for `datamask web` (background web workbench launcher)."""

from __future__ import annotations

import io
import os
import socket
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from datamask import cli as datamask_cli
from datamask import web_launcher


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class WebLauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="datamask-web-test-")
        self._old_state_dir = os.environ.get("DATAMASK_WEB_STATE_DIR")
        os.environ["DATAMASK_WEB_STATE_DIR"] = self._tmp.name
        self.port = _free_port()

    def tearDown(self) -> None:
        with redirect_stdout(io.StringIO()):
            web_launcher.stop_background()
        if self._old_state_dir is None:
            os.environ.pop("DATAMASK_WEB_STATE_DIR", None)
        else:
            os.environ["DATAMASK_WEB_STATE_DIR"] = self._old_state_dir
        self._tmp.cleanup()

    def test_start_reuse_status_and_stop(self) -> None:
        buf = io.StringIO()
        with (
            mock.patch.object(
                web_launcher, "_open_browser", return_value=True
            ) as opener,
            redirect_stdout(buf),
        ):
            self.assertEqual(
                web_launcher.start_background(self.port, open_browser=True), 0
            )
            state = web_launcher._read_state()
            self.assertIsNotNone(state)
            assert state is not None
            actual_port = state["port"]
            self.assertTrue(web_launcher._is_healthy(actual_port))
            self.assertEqual(opener.call_count, 1)
            self.assertIn(f"http://127.0.0.1:{actual_port}", opener.call_args.args[0])
            self.assertIn("datamask web 已启动", buf.getvalue())
            self.assertTrue(state["pid"] > 0)

            # A second invocation reuses the same server and only re-opens the page.
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                self.assertEqual(
                    web_launcher.start_background(None, open_browser=True), 0
                )
            self.assertEqual(web_launcher._read_state()["pid"], state["pid"])
            self.assertEqual(opener.call_count, 2)
            self.assertIn("已在运行", buf2.getvalue())

            with redirect_stdout(io.StringIO()):
                self.assertEqual(web_launcher.show_status(), 0)

        with redirect_stdout(io.StringIO()):
            self.assertEqual(web_launcher.stop_background(), 0)
        self.assertFalse(web_launcher._is_healthy(actual_port))
        self.assertIsNone(web_launcher._read_state())
        with redirect_stdout(io.StringIO()):
            self.assertEqual(web_launcher.show_status(), 1)

    def test_streamlit_cmd_uses_configurable_bind_address(self) -> None:
        with mock.patch.dict(os.environ, {"DATAMASK_WEB_ADDRESS": "0.0.0.0"}):
            cmd = web_launcher._streamlit_cmd(8501, headless=True)
        idx = cmd.index("--server.address")
        self.assertEqual(cmd[idx + 1], "0.0.0.0")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DATAMASK_WEB_ADDRESS", None)
            default_cmd = web_launcher._streamlit_cmd(8501, headless=True)
        self.assertEqual(default_cmd[default_cmd.index("--server.address") + 1], "127.0.0.1")

    def test_no_browser_does_not_launch_browser(self) -> None:
        with (
            mock.patch.object(web_launcher, "_open_browser") as opener,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                web_launcher.start_background(self.port, open_browser=False), 0
            )
        opener.assert_not_called()
        self.assertIsNotNone(web_launcher._running_state())

    def test_occupied_port_automatically_moves_to_next(self) -> None:
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            blocker.bind(("127.0.0.1", self.port))
            blocker.listen(1)
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(
                    web_launcher.start_background(self.port, open_browser=False), 0
                )
            state = web_launcher._read_state()
            assert state is not None
            self.assertNotEqual(state["port"], self.port)
            self.assertTrue(web_launcher._is_healthy(state["port"]))
            self.assertIn("自动改用", buf.getvalue())
        finally:
            with redirect_stdout(io.StringIO()):
                web_launcher.stop_background()
            blocker.close()

    def test_stale_state_is_cleaned_up(self) -> None:
        directory = Path(self._tmp.name)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "state.json").write_text(
            '{"pid": 99999999, "port": 65530}', encoding="utf-8"
        )
        with redirect_stdout(io.StringIO()):
            self.assertEqual(web_launcher.show_status(), 1)
        self.assertIsNone(web_launcher._read_state())

    def test_cli_help_lists_web_command(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as ctx:
            datamask_cli.main(["web", "--help"])
        self.assertEqual(ctx.exception.code, 0)
        text = out.getvalue()
        self.assertIn("--stop", text)
        self.assertIn("--status", text)
        self.assertIn("--no-browser", text)

        top = io.StringIO()
        with redirect_stdout(top):
            self.assertEqual(datamask_cli.main(["--help"]), 0)
        self.assertIn("web", top.getvalue())


if __name__ == "__main__":
    unittest.main()
