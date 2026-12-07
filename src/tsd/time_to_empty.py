"""Estimate time remaining until a reserve reaches zero."""

from __future__ import annotations

import argparse
import math
import os
import sys
import textwrap
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import List, Optional, Tuple

import numpy as np

from . import backtest
from . import cli as tsd_cli

DATE_FMT = "%Y-%m-%d"


@dataclass
class Options:
    """Command-line options for the forecast tool."""

    files: List[Tuple[str, str]]
    not_found: List[str]
    multi_file_mode: bool
    sigma_r: float
    sigma_q: float
    sigma_z: float
    nsims: int
    dt_forward: float
    max_days: float
    seed: Optional[int]
    allow_negative_rate: bool
    min_rate: float
    bins: int
    quantiles: Tuple[float, ...]
    drop_same_day_duplicates: bool
    fractional: bool
    auto_size: bool
    hist_min: Optional[float]
    as_of: date
    backtest: bool = False
    min_intervals: int = 3


@dataclass
class FileResult:
    """Processed results for a single input file."""

    label: str
    n_rows: int
    q_now: float
    r_now: float
    hits: np.ndarray
    finite: np.ndarray
    censored: int
    censored_pct: float
    last_date: Optional[date] = None
    ignored_after: int = 0
    already_empty: bool = False
    error: Optional[str] = None


@dataclass
class OffsetForecast:
    """Hitting times counted from the as-of date rather than the last
    reading, which is where the simulation starts."""

    as_of: date
    last_date: date
    gap: int
    hits: np.ndarray
    horizon: float
    p_empty: float
    ignored_after: int = 0

    @property
    def finite(self) -> np.ndarray:
        return self.hits[np.isfinite(self.hits)]

    @property
    def censored(self) -> int:
        return int(np.sum(~np.isfinite(self.hits)))

    @property
    def censored_pct(self) -> float:
        return (
            100.0 * self.censored / len(self.hits) if len(self.hits) else 0.0
        )


def censored_note(view: OffsetForecast, fractional: bool) -> str:
    """Describe the paths that did not empty within the horizon."""

    if view.censored == 0:
        return ""
    return (
        f"Note: {view.censored} simulations ({view.censored_pct:.1f}%) "
        f"did NOT reach zero within {fmt_horizon(view.horizon, fractional)} "
        "days "
        f"of {view.as_of.isoformat()}."
    )


def readings_as_of(
    rows: List[Tuple[date, float]], as_of: date
) -> List[Tuple[date, float]]:
    """Return the readings a forecast made on *as_of* could have used."""

    return [row for row in rows if row[0] <= as_of]


def simulation_days(max_days: float, last_date: date, as_of: date) -> float:
    """Return how far to simulate so the horizon is counted from *as_of*."""

    return max_days + max(0, (as_of - last_date).days)


def offset_forecast(
    hits: np.ndarray,
    last_date: date,
    as_of: date,
    max_days: float,
    ignored_after: int = 0,
) -> OffsetForecast:
    """Shift hitting times so that day 0 is *as_of*.

    *hits* must come from a simulation run for ``simulation_days``, so the
    horizon from *as_of* is *max_days*.  A simulation step can end past
    the horizon; such hits are treated as censored, like the rest of the
    paths that have not emptied by then.
    """

    gap = (as_of - last_date).days
    shifted = hits - gap
    shifted[shifted > max_days] = np.inf
    return OffsetForecast(
        as_of=as_of,
        last_date=last_date,
        gap=gap,
        hits=shifted,
        horizon=max_days,
        p_empty=float(np.mean(shifted <= 0.0)) if len(hits) else 0.0,
        ignored_after=ignored_after,
    )


def ignored_note(count: int, as_of: date) -> str:
    """Describe readings dropped for being dated after *as_of*."""

    if count == 0:
        return ""
    noun = "reading" if count == 1 else "readings"
    return f"{count} {noun} dated after {as_of.isoformat()} ignored"


def with_ignored_note(message: str, count: int, as_of: date) -> str:
    """Append the ignored-readings note to an error *message*."""

    note = ignored_note(count, as_of)
    return f"{message} ({note})" if note else message


def days_word(text: str) -> str:
    """Return "day" or "days" to follow the formatted count *text*."""

    return "day" if text in ("1", "-1") else "days"


def censored_quantiles(
    hits: np.ndarray, quantiles: Tuple[float, ...]
) -> np.ndarray:
    """Return linearly interpolated quantiles of all simulated paths.

    Censored paths (infinite hitting times) take part, so a quantile that
    depends on one is infinite.  With no censored paths this matches
    ``np.quantile``.
    """

    ordered = np.sort(hits)
    n_finite = int(np.sum(np.isfinite(ordered)))
    values = []
    for quantile in quantiles:
        position = quantile * (len(ordered) - 1)
        low = math.floor(position)
        high = math.ceil(position)
        if high >= n_finite:
            values.append(math.inf)
            continue
        values.append(
            ordered[low] + (ordered[high] - ordered[low]) * (position - low)
        )
    return np.array(values, dtype=float)


def parse_as_of(value: str) -> date:
    """Parse an ``--as-of`` date for argparse."""

    try:
        return datetime.strptime(value, DATE_FMT).date()
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"invalid date {value!r}; use YYYY-MM-DD"
        )


def add_display_arguments(
    group: argparse._ArgumentGroup,
    fractional_help: str = (
        "Display fractional days; default rounds to whole days"
    ),
) -> None:
    """Add the display options shared by both time-to-empty commands."""

    group.add_argument(
        "--as-of",
        type=parse_as_of,
        default=None,
        metavar="DATE",
        help=(
            "Count days to empty from DATE (YYYY-MM-DD; default: today); "
            "negative days mean already empty"
        ),
    )
    group.add_argument(
        "--bins",
        type=int,
        default=24,
        help="Target number of histogram bins (default: 24)",
    )
    group.add_argument(
        "--quantiles",
        type=str,
        default="0.10,0.25,0.50,0.75,0.90",
        help=(
            "Comma-separated quantiles to report "
            "(default: 0.10,0.25,0.50,0.75,0.90)"
        ),
    )
    group.add_argument(
        "--fractional",
        action="store_true",
        help=fractional_help,
    )
    group.add_argument(
        "--hist-min",
        type=float,
        default=None,
        help=(
            "Earliest day shown in histogram (default: 0, or earlier if "
            "some simulations are already empty); ignored with --auto-size"
        ),
    )
    group.add_argument(
        "--auto-size",
        action="store_true",
        help=(
            "Fit histogram x-axis to where the data has mass; "
            "overrides --hist-min"
        ),
    )


def check_display_arguments(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> None:
    """Reject display options that would break the histogram."""

    if args.hist_min is not None and not math.isfinite(args.hist_min):
        parser.error("--hist-min must be a finite number")
    if getattr(args, "backtest", False):
        used = [
            "--" + dest.replace("_", "-")
            for dest in (
                "bins",
                "quantiles",
                "fractional",
                "hist_min",
                "auto_size",
            )
            if getattr(args, dest) != parser.get_default(dest)
        ]
        if used:
            parser.error(
                f"{', '.join(used)} only affect the forecast display, "
                "not --backtest"
            )


def resolve_tsd_dir() -> str:
    """Return the directory containing tsd series data."""

    tsd_cli.get_config()
    tsd_cli.require_series_dir()
    return tsd_cli.G_CONFIG["series_dir"].rstrip(os.sep) or os.sep


def resolve_name_via_series_dir(
    pattern: str, tsd_dir: str
) -> List[Tuple[str, str]]:
    """Return matching ``(name, path)`` pairs from the configured series dir."""

    try:
        names = sorted(os.listdir(tsd_dir))
    except OSError as exc:
        sys.exit(f"Cannot list series directory {tsd_dir!r}: {exc}")

    matches = []
    for name in names:
        if name.endswith("~") or name.endswith(".cfg"):
            continue
        if pattern in name:
            matches.append((name, os.path.join(tsd_dir, name)))
    return matches


def parse_args() -> Options:
    """Parse command-line arguments and return validated options."""

    parser = argparse.ArgumentParser(
        description=(
            "State-space random-walk rate + Monte-Carlo "
            "time-to-empty estimator"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.fill(tsd_cli.SERIES_DIR_HELP),
    )

    inp = parser.add_argument_group("input")
    inp.add_argument(
        "files",
        nargs="*",
        metavar="FILE",
        help="File names relative to the tsd series directory",
    )
    inp.add_argument(
        "-f",
        "--file",
        dest="file_path",
        metavar="PATH",
        help="Path to a single data file",
    )
    inp.add_argument(
        "--keep-same-day",
        dest="drop_same_day",
        action="store_false",
        help="Keep all readings on the same day (default: keep only the last)",
    )

    kf = parser.add_argument_group("Kalman filter")
    kf.add_argument(
        "--sigma-r",
        type=float,
        default=0.50,
        help="Rate random-walk diffusion per sqrt(day) (default: 0.50)",
    )
    kf.add_argument(
        "--sigma-q",
        type=float,
        default=0.25,
        help="Quantity process-noise diffusion per sqrt(day) (default: 0.25)",
    )
    kf.add_argument(
        "--sigma-z",
        type=float,
        default=0.50,
        help="Measurement noise std on observed quantity (default: 0.50)",
    )

    mc = parser.add_argument_group("Monte Carlo")
    mc.add_argument(
        "--nsims",
        type=int,
        default=None,
        help=(
            "Number of forward simulations "
            "(default: 20000, or 2000 with --backtest)"
        ),
    )
    mc.add_argument(
        "--dt-forward",
        type=float,
        default=1.0,
        help="Simulation step in days (default: 1.0)",
    )
    mc.add_argument(
        "--max-days",
        type=float,
        default=3650.0,
        help="Forward horizon in days from the as-of date (default: 3650)",
    )
    mc.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Random seed for reproducibility",
    )
    mc.add_argument(
        "--allow-negative-rate",
        action="store_true",
        help=(
            "Allow simulated rate to go negative (net gains); "
            "default clips to 0"
        ),
    )
    mc.add_argument(
        "--min-rate",
        type=float,
        default=0.0,
        help="Lower bound for simulated rate (default: 0.0)",
    )

    disp = parser.add_argument_group("display")
    add_display_arguments(disp)

    backtest.add_backtest_arguments(parser)

    args = parser.parse_args()
    args.nsims = backtest.resolve_nsims(args.nsims, args.backtest, 20000)
    if args.min_intervals < 1:
        parser.error("--min-intervals must be at least 1")
    steps_per_day = 1.0 / args.dt_forward if args.dt_forward > 0 else 0.0
    if (
        args.backtest
        and math.isfinite(steps_per_day)
        and float(round(steps_per_day)) != steps_per_day
    ):
        # Readings fall on whole days, which must also be simulation steps.
        parser.error("with --backtest, --dt-forward must divide one day")

    try:
        quantiles = tuple(float(x) for x in args.quantiles.split(","))
    except ValueError:
        parser.error(
            "invalid --quantiles; use comma-separated floats in (0,1)"
        )
    if not all(0 < q < 1 for q in quantiles):
        parser.error("quantiles must be in (0,1)")

    def option(name: str) -> str:
        return "--" + name.replace("_", "-")

    # Comparisons with NaN are always false, so "<= 0" alone would let NaN
    # through: finiteness is checked explicitly.
    for name in ("nsims", "bins"):
        if getattr(args, name) <= 0:
            parser.error(f"{option(name)} must be positive")
    for name in ("dt_forward", "max_days"):
        value = getattr(args, name)
        if not math.isfinite(value) or value <= 0:
            parser.error(f"{option(name)} must be a positive finite number")
    for name in ("sigma_r", "sigma_q", "sigma_z"):
        value = getattr(args, name)
        if not math.isfinite(value) or value < 0:
            parser.error(
                f"{option(name)} must be a non-negative finite number"
            )
    if args.sigma_r == args.sigma_q == args.sigma_z == 0:
        # The Kalman gain then divides by a zero innovation variance.
        parser.error("--sigma-r, --sigma-q and --sigma-z cannot all be zero")
    if not math.isfinite(args.min_rate):
        parser.error("--min-rate must be a finite number")
    check_display_arguments(parser, args)
    if args.dt_forward > args.max_days:
        parser.error("--dt-forward cannot exceed --max-days")

    multi_file_mode = bool(args.files)
    files: List[Tuple[str, str]] = []
    not_found: List[str] = []

    if args.files:
        tsd_dir = resolve_tsd_dir()
        for name in args.files:
            path = os.path.join(tsd_dir, name)
            if os.path.exists(path):
                files.append((name, path))
            else:
                matches = resolve_name_via_series_dir(name, tsd_dir)
                if matches:
                    files.extend(matches)
                else:
                    not_found.append(name)

        seen = set()
        unique: List[Tuple[str, str]] = []
        for label, path in files:
            if path not in seen:
                seen.add(path)
                unique.append((label, path))
        files = unique

    if args.file_path:
        label = os.path.basename(args.file_path)
        files.append((label, args.file_path))
        if not args.files:
            multi_file_mode = False

    if not files and not not_found:
        parser.error("Specify at least one file: use FILE arguments or -f.")

    return Options(
        files=files,
        not_found=not_found,
        multi_file_mode=multi_file_mode,
        sigma_r=args.sigma_r,
        sigma_q=args.sigma_q,
        sigma_z=args.sigma_z,
        nsims=args.nsims,
        dt_forward=args.dt_forward,
        max_days=args.max_days,
        seed=args.seed,
        allow_negative_rate=args.allow_negative_rate,
        min_rate=args.min_rate,
        bins=args.bins,
        quantiles=quantiles,
        drop_same_day_duplicates=args.drop_same_day,
        fractional=args.fractional,
        auto_size=args.auto_size,
        hist_min=args.hist_min,
        as_of=args.as_of if args.as_of is not None else date.today(),
        backtest=args.backtest,
        min_intervals=args.min_intervals,
    )


def read_data(
    path: str, drop_same_day_duplicates: bool
) -> List[Tuple[date, float]]:
    """Read and parse sorted ``(date, quantity)`` pairs from *path*."""

    rows: List[Tuple[date, float]] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            parts = stripped.split()
            if len(parts) < 2:
                continue
            try:
                day = datetime.strptime(parts[0], DATE_FMT).date()
                quantity = float(round(float(parts[1])))
            except ValueError:
                continue
            rows.append((day, quantity))
    if not rows:
        sys.exit("No valid rows found.")

    rows.sort(key=lambda x: x[0])
    if drop_same_day_duplicates:
        dedup = {}
        for day, quantity in rows:
            dedup[day] = quantity
        rows = sorted(dedup.items(), key=lambda x: x[0])
    return rows


def compute_time_axis(
    rows: List[Tuple[date, float]],
) -> Tuple[np.ndarray, np.ndarray]:
    """Convert rows to ``(days_from_start, quantity)`` arrays."""

    start = rows[0][0]
    t_days = np.array([(day - start).days for (day, _) in rows], dtype=float)
    quantities = np.array([qty for (_, qty) in rows], dtype=float)
    return t_days, quantities


def consumption_only_quantities(q: np.ndarray) -> np.ndarray:
    """Return a decreasing series that excludes replenishments.

    Each decrease is retained as consumption, while flat or increasing
    observations contribute no consumption.  Anchoring the result at the
    latest observation keeps the filtered quantity on the current scale.
    """

    if len(q) == 0:
        return q.copy()

    consumption = np.maximum(q[:-1] - q[1:], 0.0)
    remaining_consumption = np.concatenate(
        (
            np.array([consumption.sum()]),
            consumption.sum() - np.cumsum(consumption),
        )
    )
    return q[-1] + remaining_consumption


def initial_rate_guess(t: np.ndarray, q: np.ndarray) -> float:
    """Estimate an initial daily consumption rate from observed decreases."""

    rates = []
    for idx in range(1, len(t)):
        dt_value = t[idx] - t[idx - 1]
        if dt_value <= 0:
            continue
        quantity_delta = q[idx - 1] - q[idx]
        rate = quantity_delta / dt_value
        if rate > 0:
            rates.append(rate)
    if rates:
        return float(np.median(rates))
    return 1e-6


def kalman_filter_random_walk_rate(
    t: np.ndarray,
    z: np.ndarray,
    sigma_r: float,
    sigma_q: float,
    sigma_z: float,
) -> Tuple[np.ndarray, np.ndarray]:
    """Run a linear Kalman filter for quantity and consumption rate."""

    if len(t) < 2:
        state = np.array([z[-1], initial_rate_guess(t, z)], dtype=float)
        covariance = np.diag([10.0**2, 1.0**2])
        return state, covariance

    rate0 = initial_rate_guess(t, z)
    state = np.array([z[0], rate0], dtype=float)
    covariance = np.diag([10.0**2, 1.0**2])

    observation = np.array([[1.0, 0.0]])
    measurement_variance = sigma_z**2
    identity = np.eye(2)

    for idx in range(1, len(t)):
        dt_value = max(t[idx] - t[idx - 1], 1e-9)
        transition = np.array([[1.0, -dt_value], [0.0, 1.0]])
        process = np.diag([sigma_q**2 * dt_value, sigma_r**2 * dt_value])

        state = transition @ state
        covariance = transition @ covariance @ transition.T + process

        s_scalar = float((observation @ covariance @ observation.T)[0, 0])
        s_scalar += measurement_variance
        if s_scalar <= 0.0:
            # With no uncertainty left there is nothing to learn from the
            # reading, and the gain below would be 0/0.
            continue
        gain = (covariance @ observation.T) / s_scalar
        innovation = float(z[idx]) - float((observation @ state)[0])
        state = state + gain.ravel() * innovation

        kh_term = gain @ observation
        covariance = (identity - kh_term) @ covariance @ (
            identity - kh_term
        ).T + gain @ np.array([[measurement_variance]]) @ gain.T

    state[1] = max(state[1], 0.0)
    return state, covariance


def simulate_paths(
    x_mean: np.ndarray,
    P: np.ndarray,
    nsims: int,
    sigma_r: float,
    sigma_q: float,
    dt_forward: float,
    max_days: float,
    rng: np.random.Generator,
    allow_negative_rate: bool,
    min_rate: float,
    record_steps: Optional[np.ndarray] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """Simulate depletion times in days for a random-walk rate model.

    Also returns, for each step number in *record_steps*, every path's
    quantity after that step.  Callers must mask emptied paths using the
    hitting times: an emptied path's recorded quantity is not meaningful,
    and steps after every path has emptied are left at 0.
    """

    steps = (
        np.array([], dtype=int)
        if record_steps is None
        else np.asarray(record_steps, dtype=int)
    )
    recorded = np.zeros((len(steps), nsims), dtype=float)
    rows_at_step: dict = {}
    for row, step_number in enumerate(steps):
        rows_at_step.setdefault(int(step_number), []).append(row)

    try:
        cholesky = np.linalg.cholesky(P)
    except np.linalg.LinAlgError:
        values, vectors = np.linalg.eigh(P)
        values = np.maximum(values, 0.0)
        cholesky = vectors @ np.diag(np.sqrt(values))

    sampled = x_mean[:, None] + cholesky @ rng.standard_normal((2, nsims))
    quantity = sampled[0].copy()
    rate = sampled[1].copy()
    if not allow_negative_rate:
        np.clip(rate, min_rate, None, out=rate)

    hits = np.full(nsims, np.inf, dtype=float)
    active = np.ones(nsims, dtype=bool)
    recorded[rows_at_step.get(0, [])] = quantity

    sqrt_dt = math.sqrt(dt_forward)
    n_steps = math.ceil(max_days / dt_forward)

    for step in range(1, n_steps + 1):
        n_active = int(active.sum())
        if n_active == 0:
            break

        rate[active] += rng.normal(0.0, sigma_r * sqrt_dt, size=n_active)
        if not allow_negative_rate:
            rate[active] = np.maximum(rate[active], min_rate)

        quantity[active] += rng.normal(0.0, sigma_q * sqrt_dt, size=n_active)
        quantity[active] -= rate[active] * dt_forward

        newly_hit = active & (quantity <= 0.0)
        hits[newly_hit] = step * dt_forward
        active &= ~newly_hit
        recorded[rows_at_step.get(step, [])] = quantity

    return hits, recorded


def simulate_hitting_time(
    x_mean: np.ndarray,
    P: np.ndarray,
    nsims: int,
    sigma_r: float,
    sigma_q: float,
    dt_forward: float,
    max_days: float,
    rng: np.random.Generator,
    allow_negative_rate: bool,
    min_rate: float,
) -> np.ndarray:
    """Simulate depletion times in days for a random-walk rate model."""

    hits, _ = simulate_paths(
        x_mean,
        P,
        nsims,
        sigma_r,
        sigma_q,
        dt_forward,
        max_days,
        rng,
        allow_negative_rate,
        min_rate,
    )
    return hits


def make_error_result(label: str, msg: str) -> FileResult:
    """Create an error-valued file result."""

    empty = np.array([], dtype=float)
    return FileResult(
        label=label,
        n_rows=0,
        q_now=0.0,
        r_now=0.0,
        hits=empty,
        finite=empty,
        censored=0,
        censored_pct=0.0,
        error=msg,
    )


def process_file(
    label: str,
    path: str,
    opt: Options,
    rng: np.random.Generator,
) -> FileResult:
    """Run filtering and simulation for one file."""

    try:
        rows = read_data(
            path, drop_same_day_duplicates=opt.drop_same_day_duplicates
        )
    except (OSError, SystemExit) as exc:
        return make_error_result(label, str(exc))
    all_rows = rows
    rows = readings_as_of(rows, opt.as_of)
    ignored_after = len(all_rows) - len(rows)
    if not rows:
        return make_error_result(
            label,
            with_ignored_note(
                f"no readings on or before {opt.as_of.isoformat()}",
                ignored_after,
                opt.as_of,
            ),
        )

    t_days, q_obs = compute_time_axis(rows)
    q_consumption = consumption_only_quantities(q_obs)
    state, covariance = kalman_filter_random_walk_rate(
        t_days,
        q_consumption,
        sigma_r=opt.sigma_r,
        sigma_q=opt.sigma_q,
        sigma_z=opt.sigma_z,
    )
    state[0] = q_obs[-1]
    q_now = float(state[0])
    r_now = float(state[1])

    if q_obs[-1] <= 0.0:
        empty = np.array([], dtype=float)
        return FileResult(
            label=label,
            n_rows=len(rows),
            q_now=q_now,
            r_now=r_now,
            hits=empty,
            finite=empty,
            censored=0,
            censored_pct=0.0,
            last_date=rows[-1][0],
            ignored_after=ignored_after,
            already_empty=True,
        )

    hits = simulate_hitting_time(
        x_mean=state,
        P=covariance,
        nsims=opt.nsims,
        sigma_r=opt.sigma_r,
        sigma_q=opt.sigma_q,
        dt_forward=opt.dt_forward,
        max_days=simulation_days(opt.max_days, rows[-1][0], opt.as_of),
        rng=rng,
        allow_negative_rate=opt.allow_negative_rate,
        min_rate=opt.min_rate,
    )
    finite = hits[np.isfinite(hits)]
    censored = int(np.sum(~np.isfinite(hits)))
    return FileResult(
        label=label,
        n_rows=len(rows),
        q_now=q_now,
        r_now=r_now,
        hits=hits,
        finite=finite,
        censored=censored,
        censored_pct=100.0 * censored / len(hits),
        last_date=rows[-1][0],
        ignored_after=ignored_after,
    )


def round_half_up(value: float) -> int:
    """Round to the nearest whole day, halves upwards.

    ``round`` rounds halves to even, so 8.5 and 9.5 would go in opposite
    directions, and a day count and its calendar date could disagree.
    """

    return math.floor(value + 0.5)


def fmt_days(value: float, fractional: bool) -> str:
    """Format a day count."""

    if fractional:
        return f"{value:,.1f}"
    return f"{round_half_up(value):,d}"


def ascii_histogram(
    data: np.ndarray,
    bins: int,
    width: int = 60,
    hist_min: Optional[float] = None,
    auto_size: bool = False,
    fractional: bool = True,
) -> str:
    """Render an ASCII histogram of finite depletion times."""

    finite = data[np.isfinite(data)]
    if len(finite) == 0:
        return "(no depletion within horizon for any simulation)"

    data_max = float(np.max(finite))
    if hist_min is None:
        hist_min = min(0.0, float(np.min(finite)))

    if fractional:
        if auto_size:
            hist_range = None
        else:
            low = min(float(hist_min), data_max)
            hist_range = (low, data_max)
        counts, edges = np.histogram(finite, bins=bins, range=hist_range)

        def fmt(value: float) -> str:
            return f"{value:.1f}"

    else:
        if auto_size:
            low = int(math.floor(float(np.min(finite))))
        else:
            low = min(int(math.floor(hist_min)), int(math.floor(data_max)))
        high = max(int(math.ceil(data_max)), low + 1)
        bin_width = max(1, math.ceil((high - low) / bins))
        bin_edges = np.arange(low, high + bin_width, bin_width, dtype=float)
        counts, edges = np.histogram(finite, bins=bin_edges)

        def fmt(value: float) -> str:
            return f"{int(round(value))}"

    peak = counts.max()
    lines = []
    for idx in range(len(counts)):
        bar_len = int(round(width * counts[idx] / peak)) if peak > 0 else 0
        bar = "█" * bar_len
        lines.append(
            f"{fmt(edges[idx]):>8}–{fmt(edges[idx + 1]):>8} d | "
            f"{bar} {counts[idx]}"
        )
    hidden = len(finite) - int(counts.sum())
    if hidden:
        lines.append(
            f"({hidden} simulations before day {fmt(edges[0])} not shown)"
        )
    return "\n".join(lines)


def fmt_horizon(horizon: float, fractional: bool) -> str:
    """Format the horizon exactly, even when whole days are displayed."""

    return fmt_days(horizon, fractional or not float(horizon).is_integer())


def fmt_offset(value: float, fractional: bool, horizon: float) -> str:
    """Format days from the as-of date; censored values exceed the horizon."""

    if math.isfinite(value):
        return fmt_days(value, fractional)
    return ">" + fmt_horizon(horizon, fractional)


def offset_date(as_of: date, days: float) -> date:
    """Return the calendar date *days* after *as_of*."""

    return as_of + timedelta(days=round_half_up(days))


def as_of_text(view: OffsetForecast) -> str:
    """Describe the as-of date, the last reading and P(already empty)."""

    if view.gap == 0:
        when = "same day"
    else:
        when = f"{view.gap:,d} {days_word(str(view.gap))} earlier"
    text = (
        f"As of {view.as_of.isoformat()}: last reading "
        f"{view.last_date.isoformat()} ({when})"
        f"  |  P(already empty) = {100.0 * view.p_empty:.1f}%"
    )
    note = ignored_note(view.ignored_after, view.as_of)
    if note:
        text += f"\nNote: {note}."
    return text


def quantile_label(quantile: float) -> str:
    """Return a quantile as a percentage label, e.g. 0.29 -> "29".

    ``int(100 * 0.29)`` is 28, because the product is 28.999999999999996.
    Fixed-point rounding avoids that without the scientific notation
    ``g`` formats use for tiny values.
    """

    text = f"{100 * quantile:.8f}".rstrip("0").rstrip(".")
    if text in ("0", "100"):
        # Rounding has reached a percentage the (0, 1) check excludes.
        return f"{100 * quantile:.15g}"
    return text


def offset_quantile_text(
    view: OffsetForecast, quantiles: Tuple[float, ...], fractional: bool
) -> str:
    """Return quantiles as days from the as-of date with their dates."""

    parts = []
    values = censored_quantiles(view.hits, quantiles)
    for quantile, value in zip(quantiles, values):
        text = fmt_offset(float(value), fractional, view.horizon)
        if math.isfinite(value):
            text += f" d ({offset_date(view.as_of, value).isoformat()})"
        else:
            text += " d"
        parts.append(f"{quantile_label(quantile):>2s}%={text}")
    return ", ".join(parts)


def offset_histogram(
    view: OffsetForecast,
    bins: int,
    hist_min: Optional[float],
    auto_size: bool,
    fractional: bool,
) -> str:
    """Return the histogram heading and bars for days from the as-of date."""

    heading = (
        f"\nHistogram of days to empty from {view.as_of.isoformat()}"
        " (negative: already empty):"
    )
    bars = ascii_histogram(
        view.finite,
        bins=bins,
        hist_min=hist_min,
        auto_size=auto_size,
        fractional=fractional,
    )
    return heading + "\n" + bars


def offset_summary_text(view: OffsetForecast, fractional: bool) -> str:
    """Return the one-line median and IQR summary."""

    low, median, high = censored_quantiles(view.hits, (0.25, 0.5, 0.75))
    median_text = fmt_offset(float(median), fractional, view.horizon)
    median_text += " " + days_word(median_text)
    if math.isfinite(median):
        median_text += f" ({offset_date(view.as_of, median).isoformat()})"
    low_text = fmt_offset(float(low), fractional, view.horizon)
    high_text = fmt_offset(float(high), fractional, view.horizon)
    tail = (
        "with long tail"
        if np.any(~np.isfinite(view.hits))
        else "finite for nearly all sims"
    )
    return (
        f"Summary: median ≈ {median_text} from "
        f"{view.as_of.isoformat()} (IQR {low_text} to {high_text}), {tail}."
    )


def result_view(result, opt) -> OffsetForecast:
    """Return the as-of view of either command's forecast result."""

    assert result.last_date is not None
    return offset_forecast(
        result.hits,
        result.last_date,
        opt.as_of,
        opt.max_days,
        result.ignored_after,
    )


def summary_table(
    rows: List[Tuple[str, Optional[OffsetForecast], str, float]],
    quantiles: Tuple[float, ...],
    fractional: bool,
) -> str:
    """Render the multi-file summary table.

    Each row is ``(label, view, status, censored_pct)``, where *status* is
    ``""`` for a forecast or a tag such as ``"error"`` or ``"empty"``.
    """

    def sort_key(row) -> Tuple[int, float]:
        _, view, status, _ = row
        if status == "error":
            return (2, 0.0)
        if status == "empty" or view is None:
            return (1, 0.0)
        median = float(censored_quantiles(view.hits, (0.5,))[0])
        return (0, -median)

    def cells(view: Optional[OffsetForecast], status: str) -> List[str]:
        if status:
            return [status] + [""] * (len(quantiles) - 1)
        return [
            fmt_offset(float(value), fractional, view.horizon)
            for value in censored_quantiles(view.hits, quantiles)
        ]

    headers = [f"P{quantile_label(q)}" for q in quantiles]
    all_cells = [cells(row[1], row[2]) for row in rows]
    name_w = max(4, max(len(row[0]) for row in rows))
    val_w = max(
        [6]
        + [len(name) for name in headers]
        + [len(cell) for row_cells in all_cells for cell in row_cells]
    )

    lines = [
        "",
        "=== Summary: days to empty from as-of date "
        "(sorted by median, descending) ===",
        "",
    ]
    header = f"{'Name':{name_w}s}  {'gap':>5s}  {'P(empty)':>8s}"
    for name in headers:
        header += f"  {name:>{val_w}s}"
    header += f"  {'censored':>9s}"
    lines.append(header)
    lines.append("─" * len(header))

    ordered = sorted(zip(rows, all_cells), key=lambda pair: sort_key(pair[0]))
    for (label, view, status, censored_pct), row_cells in ordered:
        row = f"{label:{name_w}s}"
        row += f"  {view.gap if view else '':>5}"
        if status == "empty":
            row += f"  {100.0:>7.1f}%"
        elif view is not None and not status:
            row += f"  {100.0 * view.p_empty:>7.1f}%"
        else:
            row += f"  {'':>8s}"
        for cell in row_cells:
            row += f"  {cell:>{val_w}s}"
        row += f"  {censored_pct:>8.1f}%"
        lines.append(row)
    return "\n".join(lines)


def survival_thresholds(quantiles: np.ndarray) -> List[float]:
    """Return the finite quantiles rounded to the nearest 10 days."""

    return sorted(
        {
            float(round_half_up(v / 10) * 10)
            for v in quantiles
            if math.isfinite(v)
        }
    )


def print_ignored_note(result, opt) -> None:
    """Print the ignored-readings note for either command's result."""

    note = ignored_note(result.ignored_after, opt.as_of)
    if note:
        print(f"Note: {note}.")


def table_row(
    result, view: Optional[OffsetForecast]
) -> Tuple[str, Optional[OffsetForecast], str, float]:
    """Return a summary-table row for either command's result."""

    if result.error:
        status = "error"
    elif result.already_empty:
        status = "empty"
    else:
        status = ""
    censored_pct = view.censored_pct if view is not None else 0.0
    return (result.label, view, status, censored_pct)


def print_single(result: FileResult, opt: Options) -> None:
    """Print the full single-file report."""

    if result.error:
        sys.exit(f"ERROR: {result.error}")
    print("=== Time-to-Empty Forecast (State-space RW rate + Monte Carlo) ===")
    print(
        f"Readings: {result.n_rows}"
        f"  |  Current q_now ≈ {result.q_now:.2f}"
        f"  |  Current rate r_now ≈ {result.r_now:.4f} per day"
    )

    if result.already_empty:
        print_ignored_note(result, opt)
        print(
            "Already empty (last observed value is 0); no forecast produced."
        )
        sys.exit(0)

    view = result_view(result, opt)
    print(
        f"Model params: sigma_r={opt.sigma_r:.3f}/√day,"
        f" sigma_q={opt.sigma_q:.3f}/√day, sigma_z={opt.sigma_z:.3f}"
    )
    print(
        f"Simulations: {opt.nsims}"
        f"  |  step={opt.dt_forward} day"
        f"  |  horizon={opt.max_days} days from as-of date"
    )
    print(as_of_text(view))
    if view.censored:
        print(censored_note(view, opt.fractional))

    if len(view.finite) == 0:
        print(
            "No depletion expected within the chosen horizon "
            "given current model/settings."
        )
        sys.exit(0)

    print(
        "Quantiles:",
        offset_quantile_text(view, opt.quantiles, opt.fractional),
    )

    quantiles = censored_quantiles(view.hits, opt.quantiles)
    thresholds = survival_thresholds(quantiles)
    if thresholds:
        probs = [
            f"P[T > {fmt_days(th, opt.fractional)} d] = "
            f"{100.0 * (view.hits > th).mean():5.1f}%"
            for th in thresholds
        ]
        print("Threshold survival:", " | ".join(probs))

    print(
        offset_histogram(
            view, opt.bins, opt.hist_min, opt.auto_size, opt.fractional
        )
    )
    print("\n" + offset_summary_text(view, opt.fractional))


def section_header(label: str, total_width: int = 60) -> str:
    """Return a divider line for a named file section."""

    prefix = f"── {label} "
    return prefix + "─" * max(0, total_width - len(prefix))


def print_file_section(result: FileResult, opt: Options) -> None:
    """Print the section for one file in multi-file mode."""

    print(section_header(result.label))
    if result.error:
        print(f"ERROR: {result.error}\n")
        return
    print(
        f"Readings: {result.n_rows}"
        f"  |  q_now ≈ {result.q_now:.2f}"
        f"  |  rate ≈ {result.r_now:.4f}/day"
    )
    if result.already_empty:
        print_ignored_note(result, opt)
        print("Already empty (last observed value is 0).\n")
        return
    view = result_view(result, opt)
    print(as_of_text(view))
    if view.censored:
        print(censored_note(view, opt.fractional))
    if len(view.finite) == 0:
        print("No depletion within horizon.\n")
        return
    print(
        offset_histogram(
            view, opt.bins, opt.hist_min, opt.auto_size, opt.fractional
        )
    )
    print()


def print_summary_table(results: List[FileResult], opt: Options) -> None:
    """Print the multi-file quantile summary table."""

    rows = [
        table_row(
            result,
            result_view(result, opt) if result.last_date else None,
        )
        for result in results
    ]
    print(summary_table(rows, opt.quantiles, opt.fractional))


def load_rows(
    path: str, opt
) -> Tuple[Optional[List[Tuple[date, float]]], Optional[str], str]:
    """Read a series up to the as-of date.

    Returns the rows, an error message if there are none, and a note on
    readings dated after the as-of date.
    """

    try:
        rows = read_data(
            path, drop_same_day_duplicates=opt.drop_same_day_duplicates
        )
    except (OSError, SystemExit) as exc:
        return None, str(exc), ""
    kept = readings_as_of(rows, opt.as_of)
    ignored = len(rows) - len(kept)
    if not kept:
        return (
            None,
            with_ignored_note(
                f"no readings on or before {opt.as_of.isoformat()}",
                ignored,
                opt.as_of,
            ),
            "",
        )
    return kept, None, ignored_note(ignored, opt.as_of)


def backtest_series(
    opt,
) -> List[Tuple[str, Optional[list], Optional[str], str]]:
    """Load every requested series for a backtest."""

    series = []
    for label, path in opt.files:
        rows, error, note = load_rows(path, opt)
        series.append((label, rows, error, note))
    for name in opt.not_found:
        series.append((name, None, f"no series matching {name!r} found", ""))
    return series


def make_forecaster(opt: Options) -> "backtest.Forecaster":
    """Return this model's forecast function for the backtest."""

    # The backtest forecasts from each origin twice (see run_backtest), and
    # refitting the filter is the costly part, so fits are kept by origin.
    fits: dict = {}

    def fit(rows):
        key = (len(rows), rows[-1])
        if key not in fits:
            t_days, q_obs = compute_time_axis(rows)
            state, covariance = kalman_filter_random_walk_rate(
                t_days,
                consumption_only_quantities(q_obs),
                sigma_r=opt.sigma_r,
                sigma_q=opt.sigma_q,
                sigma_z=opt.sigma_z,
            )
            state[0] = q_obs[-1]
            fits[key] = (state, covariance)
        state, covariance = fits[key]
        return state.copy(), covariance.copy()

    def forecast(rows, leads, rng):
        state, covariance = fit(rows)
        steps = np.round(leads / opt.dt_forward).astype(int)
        hits, recorded = simulate_paths(
            x_mean=state,
            P=covariance,
            nsims=opt.nsims,
            sigma_r=opt.sigma_r,
            sigma_q=opt.sigma_q,
            dt_forward=opt.dt_forward,
            max_days=opt.max_days,
            rng=rng,
            allow_negative_rate=opt.allow_negative_rate,
            min_rate=opt.min_rate,
            record_steps=steps,
        )
        # The model observes readings with noise; a path that has emptied
        # reads exactly 0 (see "Turning a forecast into a CDF").
        noise = rng.normal(0.0, opt.sigma_z, size=recorded.shape)
        emptied = hits[None, :] <= (steps * opt.dt_forward)[:, None]
        readings = np.where(emptied, 0.0, np.maximum(recorded + noise, 0.0))
        hits[hits > opt.max_days] = np.inf
        return backtest.Forecast(hits=hits, readings=readings)

    return forecast


def main() -> None:
    """Run the forecast CLI."""

    opt = parse_args()
    rng = np.random.default_rng(opt.seed)

    if opt.backtest:
        sys.exit(
            backtest.run_cli(
                backtest_series(opt),
                lambda: make_forecaster(opt),
                "state-space RW rate",
                opt.min_intervals,
                opt.max_days,
                rng,
                f"Backtest model: sigma_r={opt.sigma_r:.3f}"
                f"  sigma_q={opt.sigma_q:.3f}  sigma_z={opt.sigma_z:.3f}"
                f"  |  simulations={opt.nsims}  step={opt.dt_forward} d"
                f"  horizon={opt.max_days} d",
            )
        )

    results: List[FileResult] = []
    for label, path in opt.files:
        results.append(process_file(label, path, opt, rng))
    for name in opt.not_found:
        results.append(
            make_error_result(name, f"no series matching {name!r} found")
        )

    if opt.multi_file_mode:
        print(
            f"Model: sigma_r={opt.sigma_r:.3f}"
            f"  sigma_q={opt.sigma_q:.3f}"
            f"  sigma_z={opt.sigma_z:.3f}"
        )
        print(
            f"Simulations: {opt.nsims}"
            f"  |  step={opt.dt_forward} d"
            f"  |  horizon={opt.max_days} d from as-of date"
        )
        print()
        for result in results:
            print_file_section(result, opt)
        print_summary_table(results, opt)
    else:
        print_single(results[0], opt)

    if any(result.error for result in results):
        sys.exit(1)


if __name__ == "__main__":
    main()
