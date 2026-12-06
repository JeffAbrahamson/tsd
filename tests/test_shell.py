"""Tests for the bash helpers in ``shell/tsd.bash``."""

import os
import shutil
import subprocess
import sys
from datetime import date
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


@pytest.fixture
def series_dir(tmp_path, env):
    directory = tmp_path / "series"
    directory.mkdir(mode=0o700)
    env["TSD_DIR"] = str(directory)
    return directory


@pytest.mark.parametrize(
    "helper",
    ["tsd-stats", "tsd-m-count", "tsd-y-count", "tsd-m-sum", "tsd-y-sum"],
)
def test_missing_series_is_reported_once(helper, series_dir, env):
    result = run_helper(f"{helper} nosuch", env)

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == (
        f"No series named 'nosuch' (looked for {series_dir}/nosuch); "
        "tsd -L lists them.\n"
    )


def test_stats_on_empty_series(series_dir, env):
    (series_dir / "water").write_text("")

    result = run_helper("tsd-stats water", env)

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "Series water has no values yet.\n"


def test_stats_on_constant_series(series_dir, env):
    """Equal values must give σ = 0, not NaN from rounding."""

    (series_dir / "water").write_text(
        "2026-01-01\t0.1\n2026-01-02\t0.1\n2026-01-03\t0.1\n"
    )

    result = run_helper("tsd-stats water", env)

    assert result.returncode == 0
    assert result.stdout == "µ = 0.1   σ = 0.0   n = 3\n"


def test_stats_ignores_blank_and_malformed_lines(series_dir, env):
    (series_dir / "water").write_text(
        "2026-01-01\t2\n\n2026-01-02\n2026-01-03\tx\n# 100 note\n"
        "2026-01-05\tinf\n2026-01-04\t4\n"
    )

    result = run_helper("tsd-stats water", env)

    assert result.stdout == "µ = 3.0   σ = 1.0   n = 2\n"


def test_stats_with_only_blank_lines_has_no_values(series_dir, env):
    (series_dir / "water").write_text("\n\n")

    result = run_helper("tsd-stats water", env)

    assert result.returncode == 1
    assert result.stderr == "Series water has no values yet.\n"


def test_stats_keeps_precision_for_large_values(series_dir, env):
    (series_dir / "odometer").write_text(
        "2026-01-01\t100000000.1\n"
        "2026-01-02\t100000000.2\n"
        "2026-01-03\t100000000.3\n"
    )

    result = run_helper("tsd-stats odometer", env)

    assert result.stdout == "µ = 100000000.2   σ = 0.1   n = 3\n"


def test_stats_reports_name_with_backslash_verbatim(series_dir, env):
    (series_dir / "a\\tb").write_text("")

    result = run_helper("tsd-stats 'a\\tb'", env)

    assert result.stderr == "Series a\\tb has no values yet.\n"


def test_helper_without_series_prints_usage(series_dir, env):
    result = run_helper("tsd-stats", env)

    assert result.returncode == 2
    assert result.stderr == "usage: tsd-stats SERIES\n"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_unreadable_series_is_reported(series_dir, env):
    path = series_dir / "water"
    path.write_text("2026-01-01\t1\n")
    path.chmod(0)

    result = run_helper("tsd-stats water", env)

    assert result.returncode == 1
    assert result.stderr == f"Series 'water' is not readable ({path}).\n"


MESSY = (
    "2026-01-01\t2\n\n2026-01-02\n2026-01-03\tx\n# 100 note\n"
    "2026-02-01\t3\n2026-02-01\t4\n"
)


def test_month_count_skips_non_readings(series_dir, env):
    (series_dir / "water").write_text(MESSY)

    result = run_helper("tsd-m-count water", env)

    assert result.returncode == 0
    assert result.stdout.split() == ["1", "2026-01", "1", "2026-02"]


def test_month_sum_skips_non_readings(series_dir, env):
    (series_dir / "water").write_text(MESSY)

    result = run_helper("tsd-m-sum water", env)

    assert result.stdout == "2026-01\t2\n2026-02\t7\n"


def test_year_sum_skips_non_readings(series_dir, env):
    (series_dir / "water").write_text(MESSY)

    result = run_helper("tsd-y-sum water", env)

    assert result.stdout == "2026\t9\n"


def test_month_sum_keeps_decimal_precision(series_dir, env):
    (series_dir / "water").write_text(
        "2026-01-01\t12345.25\n2026-01-02\t0.5\n"
    )

    result = run_helper("tsd-m-sum water", env)

    assert result.stdout == "2026-01\t12345.75\n"


def test_readings_accept_windows_line_endings(series_dir, env):
    (series_dir / "water").write_text("2026-01-01\t3\r\n2026-01-02\t5\r\n")

    result = run_helper("tsd-y-sum water", env)

    assert result.stdout == "2026\t8\n"


def test_month_count_handles_unsorted_files(series_dir, env):
    (series_dir / "water").write_text(
        "2026-01-05\t1\n2026-02-01\t1\n2026-01-07\t1\n2026-01-05\t2\n"
    )

    result = run_helper("tsd-m-count water", env)

    assert result.stdout.split() == ["2", "2026-01", "1", "2026-02"]


def test_value_keeps_decimals(series_dir, env):
    (series_dir / "mass").write_text("2026-01-01\t2.9\n2026-01-02\t3.25\n\n")

    result = run_helper("tsd-value mass", env)

    assert result.returncode == 0
    assert result.stdout == "3.25\n"


def test_value_on_empty_series(series_dir, env):
    (series_dir / "mass").write_text("")

    result = run_helper("tsd-value mass", env)

    assert result.returncode == 1
    assert result.stderr == "Series mass has no values yet.\n"


def test_group_sums_decimals(series_dir, env):
    (series_dir / "jar-a").write_text("2026-01-01\t2.9\n")
    (series_dir / "jar-b").write_text("2026-01-01\t1\n2026-01-03\t3.2\n")
    (series_dir / "jar-empty").write_text("")
    (series_dir / "other").write_text("2026-01-01\t100\n")

    result = run_helper("tsd-group jar-", env)

    assert result.returncode == 0
    lines = result.stdout.splitlines()
    # tsd -L lists series in directory order.
    assert sorted(lines[:-1]) == [
        "jar-a                       3    g   2026-01-01",
        "jar-b                       3    g   2026-01-03",
    ]
    assert lines[-1] == "  Σ=6.1"

    result = run_helper("tsd-group jar- quiet", env)

    assert result.stdout == "  Σ=6.1\n"


def test_last_repeats_decimal_value(series_dir, env):
    (series_dir / "mass").write_text("2026-01-01\t2.9\n")

    result = run_helper("tsd-last mass", env)

    assert result.returncode == 0
    lines = (series_dir / "mass").read_text().splitlines()
    assert len(lines) == 2
    assert lines[-1].split()[1] == "2.9"


def test_last_repeats_negative_value(series_dir, env):
    (series_dir / "balance").write_text("2026-01-01\t-2.5\n")

    result = run_helper("tsd-last balance", env)

    assert result.returncode == 0, result.stderr
    lines = (series_dir / "balance").read_text().splitlines()
    assert lines[-1].split()[1] == "-2.5"


def test_group_fails_when_series_cannot_be_listed(tmp_path, env):
    env["TSD_DIR"] = str(tmp_path / "missing")

    result = run_helper("tsd-group jar-", env)

    assert result.returncode != 0
    assert "Σ" not in result.stdout


def test_last_without_series_prints_its_own_usage(series_dir, env):
    result = run_helper("tsd-last", env)

    assert result.returncode == 2
    assert result.stderr == "usage: tsd-last SERIES\n"


def test_group_handles_names_with_spaces(series_dir, env):
    (series_dir / "jar a").write_text("2026-01-01\t1.5\n")
    (series_dir / "jar*").write_text("2026-01-01\t2\n")

    result = run_helper("tsd-group jar quiet", env)

    assert result.returncode == 0
    assert result.stdout == "  Σ=3.5\n"
    assert result.stderr == ""


def test_group_on_empty_directory(series_dir, env):
    result = run_helper("tsd-group", env)

    assert result.returncode == 0
    assert result.stdout == "  Σ=0\n"
    assert result.stderr == ""


@pytest.mark.parametrize("name", ["../outside", "a/../../outside"])
@pytest.mark.parametrize("helper", ["tsd-stats", "tsd-series-path"])
def test_series_name_cannot_leave_series_dir(helper, name, series_dir, env):
    (series_dir.parent / "outside").write_text("2026-01-01\t1\n")

    result = run_helper(f"{helper} {name}", env)

    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == (
        f"Series names must stay inside the series directory: {name}\n"
    )


def test_series_in_subdirectory_is_allowed(series_dir, env):
    (series_dir / "garden").mkdir()
    (series_dir / "garden" / "water").write_text("2026-01-01\t1\n")

    result = run_helper("tsd-value garden/water", env)

    assert result.returncode == 0
    assert result.stdout == "1\n"


def test_value_takes_latest_date_not_last_line(series_dir, env):
    (series_dir / "mass").write_text(
        "2026-01-05\t5\n2026-01-01\t1\n# comment\n"
    )

    result = run_helper("tsd-value mass", env)

    assert result.returncode == 0
    assert result.stdout == "5\n"


def test_value_takes_last_reading_of_the_same_day(series_dir, env):
    # A plain sort would compare the values too, as text, and pick 9.
    (series_dir / "mass").write_text(
        "2026-01-05\t9\n2026-01-05\t10\n2026-01-01\t1\n"
    )

    result = run_helper("tsd-value mass", env)

    assert result.stdout == "10\n"


def test_last_repeats_latest_date_not_last_line(series_dir, env):
    (series_dir / "mass").write_text("2026-01-05\t5\n2026-01-01\t1\n")

    result = run_helper("tsd-last mass", env)

    assert result.returncode == 0
    lines = (series_dir / "mass").read_text().splitlines()
    assert lines[-1].split()[0] == date.today().isoformat()
    assert float(lines[-1].split()[1]) == 5


def test_group_takes_latest_date_not_last_line(series_dir, env):
    (series_dir / "jar-a").write_text("2026-01-05\t5\n2026-01-01\t1\n")

    result = run_helper("tsd-group jar-", env)

    assert result.stdout == (
        "jar-a                       5    g   2026-01-05\n  Σ=5\n"
    )
