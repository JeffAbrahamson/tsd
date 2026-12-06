#!/usr/bin/python3

"""Maintain daily time series data."""


import datetime
import getopt
import math
import os
import re
import shlex
import stat
from pathlib import Path
import subprocess
import sys
import textwrap

import dateutil.parser


G_VERSION = 0.1
G_CONFIG = {}
CONFIG_SUBPATH = Path("tsd") / "config"
SERIES_DIR_HELP = (
    "Series files are read from $TSD_DIR if set, else from series_dir in "
    "$XDG_CONFIG_HOME/tsd/config (default: ~/.config/tsd/config), "
    "else from ~/tsd. That directory must already exist."
)


# ############################################################
# Time series management


FIELD_SEPARATOR = re.compile(r"[ \t]+")
READING_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
READING_VALUE = re.compile(
    r"[-+]?([0-9]+[.]?[0-9]*|[.][0-9]+)([eE][-+]?[0-9]+)?"
)


def is_reading(fields):
    """Whether a split series line is a reading: a date and a number.

    The same definition as _tsd_readings in shell/tsd.bash, so tsd and
    the helpers agree on which reading is the latest.
    """
    return (
        len(fields) >= 2
        and READING_DATE.fullmatch(fields[0]) is not None
        and READING_VALUE.fullmatch(fields[1]) is not None
    )


def recent_data(series, verbose):
    """Show the latest readings in the series, each line as written.

    Blank, comment and malformed lines are left out, and a trailing CR
    is dropped.

    "Latest" is by date, so a back-dated entry appended later does not
    show as recent.  Readings on the same day keep their file order.
    If verbose, show more values.
    If testing, return array of lines to print without printing.
    """

    sname = series_name(series, verbose)

    # Split as awk does, on "\n" and then on spaces and tabs only:
    # str.split() and splitlines() would also break on other Unicode
    # whitespace, and the helpers would then disagree about the latest.
    with open(sname, "r", encoding="UTF-8", newline="") as series_fp:
        raw_lines = series_fp.read().split("\n")
    readings = []
    for line in raw_lines:
        line = line.removesuffix("\r")
        fields = FIELD_SEPARATOR.split(line.strip(" \t"))
        if is_reading(fields):
            readings.append((fields[0], line))
    # sorted() is stable, which keeps same-day readings in file order.
    lines = [line for _, line in sorted(readings, key=lambda r: r[0])]
    if verbose:
        my_lines = lines[-10:]
    else:
        my_lines = lines[-2:]
    if G_CONFIG["testing"]:
        return my_lines
    for line in my_lines:
        print(line)


def create_series(series, diff, verbose):
    """Initialize a new series.

    series - name of the new series
    diff   - if True, the series is the discrete derivative of the data points
    """
    sname = series_name(series, verbose, create=True)
    open(sname, "w").close()

    # For now, we have nothing to write to config if not a diff sequence
    if diff:
        with open(series_config_name(sname), "w") as series_fp:
            # opposite would be 'diff_type='
            series_fp.write("diff_type=1\n")
            series_fp.close()


def add_point(series, when, value, verbose=False):
    """Add (when, value) to series."""

    sname = series_name(series, verbose, create=False)
    with open(sname, "a") as series_fp:
        new_line = "{0}\t{1}\n".format(when, value)
        series_fp.write(new_line)
        if verbose:
            print(new_line)
    return


def show_series_config(sname, verbose=False):
    """Display the series config values.

    If verbose, include comments.
    If testing, return what we would have printed
    """
    config_text = _show_series_config(sname, verbose=verbose)
    if G_CONFIG["testing"]:
        return config_text
    print(config_text)


def _show_series_config(sname, verbose=False):
    """Display the series config values.

    If verbose, include comments.
    """
    config_lines = _get_config_raw(
        series_name(series_config_name(sname), verbose=verbose)
    ).splitlines()
    if verbose:
        return config_lines
    config_text = ""
    for line in config_lines:
        if line[0] != "#":
            config_text += line + "\n"
    return config_text


def edit_series_config(series, verbose):
    """Edit the series config values."""

    config_name = series_config_name(series_name(series, verbose))
    editor = os.environ.get("EDITOR")
    if not editor:
        print("EDITOR is not defined in the environment.")
        return
    # Probably better would be to make a copy and edit the copy
    edit_command = editor.split()
    edit_command.append(config_name)
    subprocess.call(edit_command)
    return


def list_series(verbose=False):
    """List available series.

    If verbose, note configs.
    """

    series = dict()
    series_dir = series_dir_name()
    for filename in os.listdir(series_dir):
        if filename.endswith("~"):
            continue
        if filename.endswith(".cfg"):
            if verbose:
                series[filename[:-4]] = True
        else:
            if filename not in series:
                series[filename] = False
    if G_CONFIG["testing"]:
        return series
    for [time_series_name, val] in series.items():
        if verbose:
            print(
                "{0}  {1}".format(
                    time_series_name, "[has config]" if val else ""
                )
            )
        else:
            print(time_series_name)
    return


def list_commands():
    """List available commands on a series.

    Useful for bash command completion.
    """

    commands = ["edit", "config", "init"]
    commands.sort()
    return commands


def series_dir_problem(series_dir, source):
    """Explain why the series directory is unusable and what to do.

    source says where the directory came from, as recorded by
    get_config().  Return None when the directory exists.
    """
    # abspath() makes the mkdir hint work from any directory, and drops
    # get_config()'s trailing separator: stat("file/") fails with
    # ENOTDIR, which would misreport a regular file as inaccessible.
    path = os.path.abspath(str(series_dir))
    try:
        mode = os.stat(path).st_mode
    except FileNotFoundError:
        reason = "does not exist"
    except OSError as err:
        reason = f"cannot be accessed ({err.strerror})"
    else:
        if stat.S_ISDIR(mode):
            return None
        reason = "is not a directory"
    lines = [f"Series directory {path!r} {reason} ({source})."]
    if reason == "does not exist":
        lines.append(
            "To keep series there, create it: "
            f"mkdir -p -m 700 {shlex.quote(path)}"
        )
    if os.environ.get("TSD_DIR"):
        # $TSD_DIR overrides the config, so editing series_dir won't help.
        lines.append("To use another directory, change or unset $TSD_DIR.")
    else:
        lines.append(
            f"To use another directory, set series_dir in "
            f"{config_file_name()} or $TSD_DIR."
        )
    return "\n".join(lines)


def require_series_dir():
    """Exit with an explanation if the series directory is unusable."""
    problem = series_dir_problem(
        G_CONFIG["series_dir"], G_CONFIG["series_dir_source"]
    )
    if problem:
        sys.exit(problem)


def series_dir_name():
    """Return the name of the series directory."""
    series_dir = G_CONFIG["series_dir"]
    # Never create it: a mistyped command on a machine not meant to hold
    # series would otherwise start keeping data in an unintended place.
    require_series_dir()
    perms = os.stat(series_dir)
    if not G_CONFIG.get("testing") and perms.st_mode & 0o777 != 0o700:
        sys.stderr.write(
            "Warning: data directory " + series_dir + " is not 0700\n"
        )
    return series_dir


def series_name(series, verbose, create=False):
    """Compute the filename of the series and return it.

    If create, it must not exist.
    If not create, it must exist.
    Else we exit.
    """
    if ".." in series.split("/"):
        sys.exit(
            f"Series names must stay inside the series directory: {series}"
        )
    series_dir = series_dir_name()
    sname = series_dir + series
    exists = os.path.exists(sname)
    if not exists:
        if not create:
            print('Series "%s" does not exist, use init to create.' % series)
            if verbose:
                print("  (filename=%s)" % sname)
            sys.exit(1)
        if verbose:
            print('Will create series "%s"' % series)

    if exists and create:
        print('Series "%s" exists, creation not permitted.' % series)
        if verbose:
            print("  (filename=%s)" % sname)
        sys.exit(1)

    return sname


def series_config_name(sname):
    """Provide name of config file."""

    return sname + ".cfg"


def series_config(sname):
    """Return config as a dict.

    Note that values are always strings.  Client must
    do the cast if needed.
    """
    config_name = series_config_name(sname)
    config = _get_config(config_name)
    return config


# ############################################################
# Admin and options


def copyright_short():
    """Print copyright."""

    print("Time Series Data (tsd), copyright 2011, by Jeff Abrahamson.")
    print("Version ", G_VERSION)
    return


def copyright_long():
    """Print copyright and GPL info."""

    print(
        """Time Series Data (tsd)
Copyright (C) 2011 by Jeff Abrahamson

This program is free software; you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation; either version 2 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program; if not, write to the Free Software
Foundation, Inc., 675 Mass Ave, Cambridge, MA 02139, USA.
    """
    )
    return


def usage(verbose):
    """Print a usage message."""

    if verbose:
        copyright_long()
    else:
        copyright_short()
    print()
    print(
        """tsd -VhL
tsd --series-dir
tsd series
tsd series <value>
tsd series [-v] %s

    -v   verbose output
    -V   print version number and exit
    -h   print this help message
    -d   use date rather than current date
    -D   when used with init, indicates the series is cumulative
         (i.e., the data is the difference between successive points)
    -L   list available series (with -v, show more info)
    -C   list available commands that act on a series
    --series-dir  print the series directory and exit

    series  is a time series name.  By itself, prints its latest few
            readings by date.  If it is followed by a value, that value is
            assigned to the date (default is today, cf. -d).

    config  display series configuration (with -v, include comments)
    edit    permit editing of series configuration
    init    initializes a new time series
    Examples:
            $ tsd temp init          # Create the time series calle temp
            $ tsd temp 22.3          # It is 22.3 degrees today
            $ tsd temp               # will print today's date and temperature
"""
        % "|".join(list_commands())
    )
    print(textwrap.fill(SERIES_DIR_HELP, width=76))
    return


def get_opts():
    """Get options."""

    options = {}
    options["verbose"] = False
    options["args"] = []
    options["date"] = datetime.date.today()
    options["diff"] = False  # only meaningful for init
    options["list"] = False
    options["commands"] = False
    options["series_dir"] = False

    try:
        opts, args = getopt.gnu_getopt(
            sys.argv[1:], "hvVd:DLC", ["series-dir"]
        )
    except getopt.GetoptError:
        usage(False)
        sys.exit(1)

    for option_flag, option_arg in opts:
        if option_flag == "-h":
            usage(options["verbose"])
            sys.exit(0)
        if option_flag == "-v":
            options["verbose"] = True
        if option_flag == "-V":
            copyright_short()
            sys.exit(0)
        if option_flag == "-L":
            options["list"] = True
        if option_flag == "-C":
            options["commands"] = True
        if option_flag == "-d":
            if option_arg[0] == "-":
                delta = datetime.timedelta(int(option_arg))
                options["date"] = datetime.date.today() + delta
            else:
                options["date"] = dateutil.parser.parse(option_arg).date()
        if option_flag == "-D":
            options["diff"] = True
        if option_flag == "--series-dir":
            options["series_dir"] = True

    if args:
        options["args"] = args

    if options["series_dir"]:
        if args:
            sys.exit("tsd: --series-dir takes no other arguments.")
        # Lets the shell helpers share this lookup and its checks.  Skip
        # series_dir_name()'s 0700 warning: helpers call this every time.
        require_series_dir()
        print(G_CONFIG["series_dir"].rstrip(os.sep) or os.sep)
        sys.exit(0)
    if options["list"]:
        list_series(options["verbose"])
        sys.exit(0)
    if options["commands"]:
        print("\n".join(list_commands()))
        sys.exit(0)
    return options


def get_config():
    """Get the user configuration file as a dict.

    Finding a config file is not mandatory.
    Set global dict G_CONFIG.
    """
    home = Path.home()
    config = {
        "series_dir": str(home / "tsd") + os.sep,
        "testing": 0,
    }
    user_config = _get_config(config_file_name())
    # An empty value would otherwise become "/".
    empty_series_dir = user_config.get("series_dir") == ""
    if empty_series_dir:
        del user_config["series_dir"]
    config.update(user_config)
    # Cast what we can
    config["testing"] = bool(config["testing"])
    if os.environ.get("TSD_DIR"):
        config["series_dir"] = os.environ["TSD_DIR"]
        config["series_dir_source"] = "it was set by $TSD_DIR"
    elif "series_dir" in user_config:
        config["series_dir_source"] = (
            f"it was set by series_dir in {config_file_name()}"
        )
    elif empty_series_dir:
        config["series_dir_source"] = (
            f"it is the default; series_dir in {config_file_name()} is "
            "empty and $TSD_DIR is not set"
        )
    else:
        config["series_dir_source"] = (
            "it is the default; neither $TSD_DIR nor series_dir is set"
        )
    series_dir = os.path.expandvars(os.path.expanduser(config["series_dir"]))
    config["series_dir"] = series_dir.rstrip(os.sep) + os.sep
    global G_CONFIG
    G_CONFIG = config


def config_file_name():
    """Return the XDG user configuration file name."""

    config_home = os.environ.get("XDG_CONFIG_HOME")
    if config_home:
        return str(Path(config_home) / CONFIG_SUBPATH)
    return str(Path.home() / ".config" / CONFIG_SUBPATH)


def _get_config(filename):
    """Get config file by name.

    Strip lines of form ^#.*$.
    Understand lines of form name=value.
    Return the dictionary of (name, value) pairs.
    Otherwise not very sophisticated.
    """
    config = {}
    for raw_line in _get_config_raw(filename).splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, val = line.partition("=")
        if separator:
            config[key.strip()] = val.strip()
    return config


def _get_config_raw(config_name):
    """Return the config as a block of text.

    Includes embedded comments.
    """
    try:
        with open(config_name, "r") as config_fp:
            text = config_fp.read()
        return text
    except IOError:
        return ""


# ############################################################
# Main


def main():
    """Look at input from user, decide what to do, do it."""

    get_config()
    options = get_opts()

    if 0 == len(options["args"]):
        print("Missing time series name.")
        print()
        usage(options["verbose"])
        sys.exit(1)

    series = options["args"][0]
    if 1 == len(options["args"]):
        recent_data(series, options["verbose"])
        return

    command = options["args"][1]
    if "config" == command:
        show_series_config(series, options["verbose"])
        return

    if "edit" == command:
        edit_series_config(series, options["verbose"])
        return

    if "init" == command:
        create_series(series, options["diff"], options["verbose"])
        return

    # Else add a value.  float() also takes nan and inf (and overflows
    # to inf), which would be written but never read back as readings.
    try:
        value = float(command)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        sys.exit(f"tsd: not a finite number or a command: {command}")
    add_point(series, options["date"], value, verbose=options["verbose"])
    return


if __name__ == "__main__":
    main()
