"""Tests for the bash helpers in ``shell/tsd.bash``."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HELPERS = REPO_ROOT / "shell" / "tsd.bash"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None, reason="bash is not installed"
)


@pytest.fixture
def env(tmp_path):
    """An environment whose `tsd` runs this checkout, with no config."""

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tsd = bin_dir / "tsd"
    tsd.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m tsd "$@"\n')
    tsd.chmod(0o755)
    environ = dict(os.environ)
    environ.pop("TSD_DIR", None)
    environ.update(
        {
            "PATH": f"{bin_dir}{os.pathsep}{environ['PATH']}",
            "PYTHONPATH": str(REPO_ROOT / "src"),
            "HOME": str(tmp_path / "home"),
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
        }
    )
    return environ


def run_helper(command, environ):
    return subprocess.run(
        ["bash", "-c", f'source "{HELPERS}"; {command}'],
        capture_output=True,
        text=True,
        env=environ,
    )


def test_series_path_uses_tsd_dir(tmp_path, env):
    series_dir = tmp_path / "series"
    series_dir.mkdir(mode=0o700)
    env["TSD_DIR"] = str(series_dir)

    result = run_helper("tsd-series-path water", env)

    assert result.returncode == 0
    assert result.stdout == f"{series_dir}/water\n"


def test_series_path_uses_config_series_dir(tmp_path, env):
    """The helpers now honour series_dir, as the Python commands do."""

    series_dir = tmp_path / "configured"
    series_dir.mkdir(mode=0o700)
    config_dir = tmp_path / "config" / "tsd"
    config_dir.mkdir(parents=True)
    (config_dir / "config").write_text(f"series_dir={series_dir}\n")

    result = run_helper("tsd-series-path water", env)

    assert result.returncode == 0
    assert result.stdout == f"{series_dir}/water\n"


def test_missing_series_dir_stops_helpers(tmp_path, env):
    missing = tmp_path / "missing"
    env["TSD_DIR"] = str(missing)

    for helper in ("tsd-series-path", "tsd-stats", "tsd-m-count"):
        result = run_helper(f"{helper} water", env)

        assert result.returncode != 0, helper
        assert result.stdout == "", helper
        assert result.stderr.startswith(
            f"Series directory {str(missing)!r} does not exist "
            "(it was set by $TSD_DIR).\n"
        ), helper
        assert "cat:" not in result.stderr, helper
    assert not missing.exists()


def test_tsd_series_dir_option(tmp_path, env):
    series_dir = tmp_path / "series"
    series_dir.mkdir(mode=0o700)
    env["TSD_DIR"] = str(series_dir) + "/"

    result = subprocess.run(
        [sys.executable, "-m", "tsd", "--series-dir"],
        capture_output=True,
        text=True,
        env=env,
    )

    assert result.returncode == 0
    assert result.stdout == f"{series_dir}\n"


def test_tsd_series_dir_option_rejects_arguments(tmp_path, env):
    series_dir = tmp_path / "series"
    series_dir.mkdir(mode=0o755)
    env["TSD_DIR"] = str(series_dir)

    result = subprocess.run(
        [sys.executable, "-m", "tsd", "--series-dir", "water", "3"],
        capture_output=True,
        text=True,
        env=env,
    )

    assert result.returncode == 1
    assert "--series-dir takes no other arguments" in result.stderr


def test_series_path_skips_permission_warning_and_double_slash(env):
    env["TSD_DIR"] = "/"

    result = run_helper("tsd-series-path water", env)

    assert result.returncode == 0
    assert result.stdout == "/water\n"
    assert "0700" not in result.stderr
