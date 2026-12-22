"""Unit tests for the Docker entrypoint initialization logic."""

from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = ROOT / "docker" / "entrypoint.py"


def _load_entrypoint():
    spec = importlib.util.spec_from_file_location(
        "datamask_docker_entrypoint", ENTRYPOINT
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DockerEntrypointTests(unittest.TestCase):
    def test_prepare_seeds_config_rules_and_data_paths(self) -> None:
        module = _load_entrypoint()
        with tempfile.TemporaryDirectory(prefix="datamask-docker-test-") as tmp:
            root = Path(tmp)
            app = root / "app"
            app.mkdir()
            (app / "config.yaml").write_text("policy: {version: 1}\n", encoding="utf-8")
            (app / "rules.py").write_text("# rules\n", encoding="utf-8")
            module.APP_ROOT = app
            data = root / "data"
            with mock.patch.dict(
                os.environ,
                {"DATAMASK_DATA_DIR": str(data)},
                clear=True,
            ):
                out = module._prepare()
                self.assertEqual(out, data)
                self.assertEqual(
                    os.environ["DATAMASK_GUI_CONFIG"], str(data / "config.yaml")
                )
                self.assertEqual(
                    os.environ["DATAMASK_GUI_KEY_PATH"],
                    str(data / "keys" / "master.key"),
                )
                self.assertEqual(
                    os.environ["DATAMASK_GUI_RUNS_DIR"], str(data / "gui_runs")
                )
                self.assertEqual(
                    os.environ["DATAMASK_WEB_STATE_DIR"], str(data / "web")
                )
                self.assertTrue((data / "config.yaml").is_file())
                self.assertTrue((data / "rules.py").is_file())
                self.assertTrue((data / "gui_runs").is_dir())
                self.assertTrue((data / "keys").is_dir())
                self.assertTrue((data / "web").is_dir())

            # Existing config is never overwritten on restart/upgrade.
            (data / "config.yaml").write_text("custom: true\n", encoding="utf-8")
            with mock.patch.dict(
                os.environ,
                {"DATAMASK_DATA_DIR": str(data)},
                clear=True,
            ):
                module._prepare()
                self.assertEqual(
                    (data / "config.yaml").read_text(encoding="utf-8"),
                    "custom: true\n",
                )


if __name__ == "__main__":
    unittest.main()
