#!/usr/bin/python3

"""Unit test functions in tsd.py."""

import os
import shlex
import shutil
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
FIXTURES_HOME = PROJECT_ROOT / "tests" / "fixtures" / "home"
TMP_DIR = PROJECT_ROOT / "tests" / "data" / "tmp"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from tsd import cli as tsd


class TestTSD(unittest.TestCase):
    """Test functions for tsd.py."""

    def setUp(self):
        """What we need to run tests."""
        self.cwd = os.getcwd()
        self.home = os.environ.get("HOME")
        self.xdg_config_home = os.environ.pop("XDG_CONFIG_HOME", None)
        self.tsd_dir = os.environ.pop("TSD_DIR", None)
        os.chdir(PROJECT_ROOT)
        os.environ["HOME"] = str(FIXTURES_HOME)
        tsd.get_config()
        TMP_DIR.mkdir(exist_ok=True)

    def tearDown(self):
        """Clean up after ourselves."""
        shutil.rmtree(TMP_DIR, ignore_errors=True)
        os.chdir(self.cwd)
        if self.home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self.home
        if self.xdg_config_home is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self.xdg_config_home
        if self.tsd_dir is None:
            os.environ.pop("TSD_DIR", None)
        else:
            os.environ["TSD_DIR"] = self.tsd_dir

    def test_local_config(self):
        """Test that the fixture config is correct."""
        tsd.get_config()
        config = tsd.G_CONFIG
        self.assertEqual(config["series_dir"], "./tests/data/")
        self.assertEqual(config["testing"], True)
        self.assertEqual(
            tsd.config_file_name(),
            str(FIXTURES_HOME / ".config" / "tsd" / "config"),
        )

    def test_recent_data(self):
        """Test recent_data()."""
        lines = tsd.recent_data("test-short", False)
        short_expected = ["2011-01-03	4", "2011-01-05	8"]
        self.assertEqual(lines, short_expected)

        lines = tsd.recent_data("test-short", True)
        short_expected_verbose = [
            "2011-01-01	2",
            "2011-01-03	4",
            "2011-01-05	8",
        ]
        self.assertEqual(lines, short_expected_verbose)

    def test_recent_data_is_latest_by_date(self):
        """A back-dated entry appended later is not shown as recent."""
        sname = "tmp/back-dated"
        tsd.create_series(sname, False, False)
        Path(tsd.series_name(sname, False)).write_text(
            "2026-01-05\t5\n"
            "2026-01-05\t10\n"
            "\n"
            "# a comment\n"
            "2026-01-07\tnot-a-number\n"
            "2026-01-08\u00a09\n"
            "2026-01-01\t1\n"
            "2026-01-02\t1e+20\r\n"
            "2026-01-03\t.5\n",
            encoding="utf-8",
            newline="",
        )
        self.assertEqual(
            tsd.recent_data(sname, False),
            ["2026-01-05\t5", "2026-01-05\t10"],
        )
        self.assertEqual(
            tsd.recent_data(sname, True),
            [
                "2026-01-01\t1",
                "2026-01-02\t1e+20",
                "2026-01-03\t.5",
                "2026-01-05\t5",
                "2026-01-05\t10",
            ],
        )

    def test_non_finite_values_are_refused(self):
        """nan and inf would be written but never shown as readings."""
        sname = "tmp/finite"
        tsd.create_series(sname, False, False)
        argv = sys.argv
        try:
            for value in ("nan", "inf", "-inf", "1e400", "weight"):
                sys.argv = ["tsd", sname, "--", value]
                with self.assertRaises(SystemExit) as raised:
                    tsd.main()
                self.assertEqual(
                    raised.exception.code,
                    f"tsd: not a finite number or a command: {value}",
                )
        finally:
            sys.argv = argv
        self.assertEqual(tsd.recent_data(sname, True), [])
        self.assertEqual(
            Path(tsd.series_name(sname, False)).read_text(encoding="utf-8"),
            "",
        )

    def test_add_point(self):
        """Test add_point()."""
        sname = "tmp/add-points"
        tsd.create_series(sname, False, False)
        lines = tsd.recent_data(sname, True)
        self.assertEqual([], lines)
        tsd.add_point(sname, "2013-04-01", 3.1415)
        lines = tsd.recent_data(sname, True)
        self.assertEqual(["2013-04-01\t3.1415"], lines)

    def test_show_series_config(self):
        """Test show_series_config()."""
        sname = "tmp/for_its_config"
        # Create a diff series, which has a config
        tsd.create_series(sname, True, False)
        config_lines = tsd.show_series_config(sname)
        expected = "diff_type=1\n"
        self.assertEqual(expected, config_lines)
        #### Needs a test to exercise verbose=True/False

    def test_edit_series_config(self):
        """Test edit_series_config()."""
        #### Needs to be tested
        pass

    def test_list_series(self):
        """Test list_series()."""
        series = tsd.list_series()
        expected = set(
            ["test-bulge", "test-flat", "test-short", "test-square", "tmp"]
        )
        self.assertEqual(expected, set(series.keys()))

        series = tsd.list_series(verbose=True)
        expected = set(
            ["test-bulge", "test-flat", "test-short", "test-square", "tmp"]
        )
        self.assertEqual(expected, set(series.keys()))
        values = series.values()
        values = sorted(values)
        self.assertEqual([False, False, False, False, True], values)
        self.assertEqual(series["test-square"], True)

    def test_list_commands(self):
        """Test list_commands()."""

        commands = tsd.list_commands()
        self.assertEqual(["config", "edit", "init"], commands)

    def test_tsd_dir_overrides_config(self):
        """$TSD_DIR takes precedence over series_dir in the config."""
        os.environ["TSD_DIR"] = "./tests/data/tmp"
        tsd.get_config()
        self.assertEqual(tsd.G_CONFIG["series_dir"], "./tests/data/tmp/")

    def test_missing_tsd_dir_is_not_created(self):
        """A missing $TSD_DIR stops with a message naming its source."""
        missing = str(TMP_DIR / "missing")
        os.environ["TSD_DIR"] = missing
        tsd.get_config()
        with self.assertRaises(SystemExit) as raised:
            tsd.series_dir_name()
        message = str(raised.exception.code)
        self.assertIn(f"{missing!r} does not exist", message)
        self.assertIn("$TSD_DIR", message)
        self.assertFalse(os.path.exists(missing))

    def test_tsd_dir_that_is_a_file_is_rejected(self):
        """$TSD_DIR naming a regular file stops with a clear message."""
        not_dir = TMP_DIR / "plain-file"
        not_dir.write_text("", encoding="utf-8")
        os.environ["TSD_DIR"] = str(not_dir)
        tsd.get_config()
        with self.assertRaises(SystemExit) as raised:
            tsd.series_dir_name()
        message = str(raised.exception.code)
        self.assertIn(f"{str(not_dir)!r} is not a directory", message)
        self.assertIn("$TSD_DIR", message)

    def test_tsd_dir_under_a_file_is_not_called_missing(self):
        """A stat error other than ENOENT is reported, not called a typo."""
        os.environ["TSD_DIR"] = str(TMP_DIR / "plain-file" / "below")
        (TMP_DIR / "plain-file").write_text("", encoding="utf-8")
        problem = tsd.series_dir_problem(os.environ["TSD_DIR"], "source")
        self.assertIn("cannot be accessed (Not a directory)", problem)
        self.assertNotIn("mkdir", problem)

    def test_missing_tsd_dir_does_not_block_commands_list(self):
        """Completion's `tsd -C` needs no series directory."""
        os.environ["TSD_DIR"] = str(TMP_DIR / "missing")
        tsd.get_config()
        self.assertEqual(["config", "edit", "init"], tsd.list_commands())

    def test_missing_config_series_dir_is_not_created(self):
        """A configured directory is refused too, with what to do next."""
        missing = str(TMP_DIR / "missing")
        config_home = TMP_DIR / "config"
        (config_home / "tsd").mkdir(parents=True)
        config_file = config_home / "tsd" / "config"
        config_file.write_text(f"series_dir={missing}\n", encoding="utf-8")
        os.environ["XDG_CONFIG_HOME"] = str(config_home)
        tsd.get_config()
        with self.assertRaises(SystemExit) as raised:
            tsd.series_dir_name()
        self.assertEqual(
            raised.exception.code,
            f"Series directory {missing!r} does not exist "
            f"(it was set by series_dir in {str(config_file)}).\n"
            "To keep series there, create it: "
            f"mkdir -p -m 700 {shlex.quote(missing)}\n"
            f"To use another directory, set series_dir in {str(config_file)} "
            "or $TSD_DIR.",
        )
        self.assertFalse(os.path.exists(missing))

    def test_missing_tsd_dir_hint_does_not_suggest_config(self):
        """Editing series_dir cannot help while $TSD_DIR overrides it."""
        os.environ["TSD_DIR"] = "missing-relative"
        tsd.get_config()
        with self.assertRaises(SystemExit) as raised:
            tsd.series_dir_name()
        message = str(raised.exception.code)
        self.assertIn(repr(os.path.abspath("missing-relative")), message)
        self.assertIn("change or unset $TSD_DIR", message)
        self.assertNotIn("series_dir", message)

    def test_empty_series_dir_falls_back_to_default(self):
        """`series_dir=` must not silently mean the filesystem root."""
        config_home = TMP_DIR / "config"
        (config_home / "tsd").mkdir(parents=True)
        (config_home / "tsd" / "config").write_text(
            "series_dir=\n", encoding="utf-8"
        )
        os.environ["XDG_CONFIG_HOME"] = str(config_home)
        tsd.get_config()
        self.assertEqual(
            tsd.G_CONFIG["series_dir"], str(FIXTURES_HOME / "tsd") + os.sep
        )
        self.assertIn(
            "is empty and $TSD_DIR is not set",
            tsd.G_CONFIG["series_dir_source"],
        )

    def test_init_with_missing_series_dir_creates_nothing(self):
        """`tsd x init` refuses rather than creating the directory."""
        missing = TMP_DIR / "missing"
        os.environ["TSD_DIR"] = str(missing)
        tsd.get_config()
        with self.assertRaises(SystemExit) as raised:
            tsd.create_series("weight", False, False)
        self.assertIn("mkdir -p -m 700", str(raised.exception.code))
        self.assertFalse(missing.exists())

    def test_missing_default_series_dir_names_its_source(self):
        """The ~/tsd default is reported as the default."""
        os.environ["HOME"] = str(TMP_DIR)
        tsd.get_config()
        with self.assertRaises(SystemExit) as raised:
            tsd.series_dir_name()
        message = str(raised.exception.code)
        self.assertIn(f"{str(TMP_DIR / 'tsd')!r} does not exist", message)
        self.assertIn("it is the default", message)
        self.assertFalse((TMP_DIR / "tsd").exists())

    def test_series_name_cannot_leave_series_dir(self):
        """A ".." component would reach files outside the directory."""
        with self.assertRaises(SystemExit) as raised:
            tsd.series_name("../outside", False)
        self.assertEqual(
            raised.exception.code,
            "Series names must stay inside the series directory: ../outside",
        )

    def test_series_dir_name(self):
        """Test series_dir_name()."""
        dir_name = tsd.series_dir_name()
        self.assertEqual(dir_name, tsd.G_CONFIG["series_dir"])
        self.assertTrue(os.path.exists(dir_name))

    def test_series_name(self):
        """Test series_name()."""
        name = tsd.series_name("test-bulge", False)
        self.assertTrue(os.path.exists(name))
        self.assertEqual(name, "./tests/data/test-bulge")
        pass

    def test_series_config_name(self):
        """Test series_config_name()."""
        pass

    def test_series_config(self):
        """Test series_config()."""
        pass

    def test_series_config_raw(self):
        """Test series_config_raw()."""
        pass

    def test_copyright_short(self):
        """Test copyright_short()."""
        pass

    def test_copyright_long(self):
        """Test copyright_long()."""
        pass

    def test_usage(self):
        """Test usage()."""
        pass

    def test_get_opts(self):
        """Test get_opts()."""
        pass

    def test_create_series(self):
        """Test create_series()."""
        tsd.create_series("tmp/non-diff", False, False)
        expected_sname = "./tests/data/tmp/non-diff"
        try:
            stat = os.stat(expected_sname)
            self.assertEqual(stat.st_size, 0)
        except OSError as err:
            print("{0}:  Create series error: {1}".format(expected_sname, err))
            self.assertEqual("", err)

        tsd.create_series("tmp/diff", True, False)
        expected_diff_sname = "./tests/data/tmp/diff"
        try:
            stat = os.stat(expected_diff_sname)
            self.assertEqual(stat.st_size, 0)
        except OSError as err:
            print(
                "{0}:  Create diff series error: {1}".format(
                    expected_diff_sname, err
                )
            )
            self.assertEqual("", err)
        try:
            stat = os.stat(expected_diff_sname + ".cfg")
            self.assertEqual(stat.st_size, 12)
        except OSError as err:
            print(
                "{0}:  Create diff series config error: {1}".format(
                    expected_diff_sname + ".cfg", err
                )
            )
            self.assertEqual("", err)


if __name__ == "__main__":
    unittest.main()
