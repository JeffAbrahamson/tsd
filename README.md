# tsd

`tsd` is a command-line tool for managing simple daily time series.

A series is a set of `(date, float)` pairs, typically one value per day for
things like meter readings, weight, or temperature.

## Project layout

This repository now follows a standard Python layout:

- `src/tsd/`: installable package and CLI entry point
- `tests/`: unit tests and test fixtures
- `scripts/`: auxiliary analysis scripts
- `shell/`: shell completion and convenience helpers
- `docs/`: notes and design documents

## Installation

```bash
make install
```

That creates or refreshes `.venv` with the development dependencies, installs
all `tsd` commands with `pipx` in editable mode, and copies the shell helper
to `~/.dotfiles/bash/rc_post/tsd` by default. Re-running `make install` repairs
both environments and installs missing dependencies after a Python upgrade.
The pipx environment also gets the `gui` extra (PyQt6), so plot windows use
Qt, which runs natively on Wayland as well as X11. The development `.venv`
does without it because the tests never open windows.
The commands in `~/.local/bin` use the pipx environment, independently of
the development `.venv` and your current directory. If
`~/.local/bin` is not on your `PATH`, add it in your shell startup file. To
enable completion and helper functions, source the installed shell helper from
your shell startup file.

The shell helper includes bash completion plus convenience functions such as
`tsd-table`, `tsd-value`, `tsd-m-count`, `tsd-y-count`, `tsd-m-sum`,
`tsd-y-sum`, `tsd-group`, `tsd-gv`, and related filters. Those helpers ask
`tsd --series-dir` for the series directory, so they use the same directory
as the commands (see Configuration below).

Installation also exposes two utilities for estimating when a decreasing
series is likely to hit zero:

- `tsd-time-to-empty` uses a state-space random-walk rate model.
- `tsd-mc-time-to-empty` resamples historical daily consumption rates.

Both count days from today (or `--as-of DATE`), not from the last reading.
Negative days mean already empty, and each command reports the probability
that the series has already run out. With `--backtest`, either command
instead replays its forecasts from past readings and scores them against
what happened next. See `docs/time-to-empty.md`.

If you prefer non-default `pipx` locations, `make install` accepts overrides
such as `PIPX_HOME=...`, `PIPX_BIN_DIR=...`, and `PIPX_STATE_HOME=...`.

## Usage

```text
tsd -VhL
tsd series
tsd series <value>
tsd series [-v] config|edit|init

    -v   verbose output
    -V   print version number and exit
    -h   print this help message
    -d   use date rather than current date
    -D   when used with init, indicates the series is cumulative
         (i.e., the data is the difference between successive points)
    -L   list available series (with -v, show more info)
    -C   list available commands that act on a series
```

Examples:

```bash
tsd temp init
tsd temp 22.3
tsd temp
tsd-plot temp
tsd-time-to-empty toothpaste
tsd-time-to-empty -f ./sample-data.txt
tsd-mc-time-to-empty toothpaste
tsd-mc-time-to-empty -f ./sample-data.txt
```

### Plotting

Use `tsd-plot` for chronological charts and `tsd-season-plot` for repeated
year, month, or week views. Both commands honor `diff_type=1` in a series
sidecar configuration file and accept `--diff` or `--no-diff` overrides.
Cumulative readings are displayed as reset-safe usage intervals rather than
being assigned to their final reading dates. In `tsd-plot`, `--view` selects
raw readings, inferred usage, or aligned panels containing both. In both
commands, `--output FILE` saves the chart instead of opening a window. See
[docs/plotting.md](docs/plotting.md) for details, including strict
shared-coverage summation for cumulative seasonal plots.

### Daily entries and habit warnings

`tsd-today` lists the entries recorded today. It also warns on stderr about
entries present on more than four of the five preceding calendar days but
absent today:

```text
tsd-today [OPTIONS] [DAY]

DAY is YYYY-MM-DD or an integer offset from today, such as -4.

  -k, --habit-threshold-days K
  -n, --habit-history-days N
      --no-habit-threshold-check
  -v, --verbose
  -h, --help
```

For example, this checks the seven preceding days and warns for entries found
on more than five of them:

```bash
tsd-today --habit-history-days 7 --habit-threshold-days 5
```

### Configuration

User configuration is read from `$XDG_CONFIG_HOME/tsd/config`, defaulting to
`~/.config/tsd/config`. The file contains `key=value` lines:

```text
series_dir=~/tsd
habit_equivalence_prefixes=foo-,bar-
```

`TSD_DIR` overrides `series_dir` for every command and the shell helpers
(which ask `tsd --series-dir`); with neither set, series are read from
`~/tsd`. No command creates the series directory: if it is missing, the
error names it, says which setting chose it, and gives the `mkdir` command
to create it. This keeps a mistyped command on a machine not meant for tsd
from starting a series there. Equivalence prefixes combine
matching series for the habit check. With `foo-` configured, entries such as
`foo-bar`, `foo-baz`, and `foo-buz` count as the same habit. When prefixes
overlap, the longest matching prefix is used. With `--verbose`, configuration
and habit-check diagnostics are printed in a separate final block after any
habit warnings.

`tsd-mc-time-to-empty` treats each interval without a quantity increase as
uniform daily consumption and excludes refill intervals. It samples those
historical days with replacement until the current quantity is exhausted.
Recent days receive a baseline-plus-Gaussian weight:

```text
weight = 1 + amplitude * exp(-0.5 * (age_days / sigma_days)^2)
```

The Gaussian is centered on the latest reading. The defaults,
`--recency-sigma 60 --recency-amplitude 1`, double the sampling weight at the
latest reading while retaining all older history at its baseline weight.

## Development

`make test` needs no prior setup:

```bash
make test
```

It runs in `.venv`, which holds the same pinned Black version as CI, and
prepares that environment first when needed. It creates `.venv` if it is
missing, rebuilds it if it can no longer run Black, pyflakes, or pytest (for
example after a Python upgrade), and reinstalls into it if `pyproject.toml` is
newer than the last installation. When there is nothing to prepare, no setup
work is done. Preparing needs the `venv` module (`python3-venv` on Debian and
Ubuntu) and network access.

`make venv` always runs the installation step without running the checks. To
discard the environment and start again, run `rm -rf .venv`.

Setting `PYTHON` selects an environment you manage yourself, and `.venv` is then
not prepared: `make test PYTHON=/path/to/python`. Black, pyflakes, and pytest
all run through that interpreter. If an installation cannot run, for example
when offline after `pyproject.toml` changed, `make test PYTHON=.venv/bin/python`
runs the checks in the existing environment. The Black version is checked
against `pyproject.toml` so a system upgrade cannot silently change the required
formatting.
To choose the interpreter used to create `.venv` (the default is `python3`), use
`make venv VENV_PYTHON=/path/to/python`. It has no effect on an environment that
already works, so run `rm -rf .venv` first to switch.

The plotting commands use Matplotlib and Seaborn. The main data-management
command also depends on `python-dateutil`.
