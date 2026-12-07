"""Estimate time remaining by resampling historical daily consumption."""

from __future__ import annotations

import argparse
import math
import os
import sys
import textwrap
from dataclasses import dataclass
from datetime import date, timedelta
from typing import List, Optional, Tuple

import numpy as np

from . import backtest
from . import cli as tsd_cli
from .time_to_empty import (
    OffsetForecast,
    add_display_arguments,
    backtest_series,
    as_of_text,
    censored_note,
    check_display_arguments,
    offset_histogram,
    offset_quantile_text,
    offset_summary_text,
    read_data,
    print_ignored_note,
    readings_as_of,
    result_view,
    resolve_name_via_series_dir,
    resolve_tsd_dir,
    section_header,
    simulation_days,
    with_ignored_note,
    summary_table,
    table_row,
)


@dataclass
class Options:
    """Command-line options for the empirical forecast tool."""

    files: List[Tuple[str, str]]
    not_found: List[str]
    multi_file_mode: bool
    nsims: int
    max_days: int
    seed: Optional[int]
    recency_sigma: float
    recency_amplitude: float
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
class HistoricalRates:
    """Daily rates and sampling weights reconstructed from observations."""

    rates: np.ndarray
    weights: np.ndarray
    excluded_refill_intervals: int


@dataclass
class FileResult:
    """Processed empirical forecast results for one input file."""

    label: str
    n_rows: int
    q_now: float
    historical_days: int
    mean_rate: float
    weighted_mean_rate: float
    excluded_refill_intervals: int
    hits: np.ndarray
    finite: np.ndarray
    censored: int
    censored_pct: float
    last_date: Optional[date] = None
    ignored_after: int = 0
    already_empty: bool = False
    error: Optional[str] = None


def parse_args() -> Options:
    """Parse command-line arguments and return validated options."""

    parser = argparse.ArgumentParser(
        description=(
            "Empirical Monte-Carlo time-to-empty estimator using historical "
            "daily consumption rates"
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
        "--max-days",
        type=int,
        default=3650,
        help="Forward horizon in days from the as-of date (default: 3650)",
    )
    mc.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Random seed for reproducibility",
    )

    recency = parser.add_argument_group("recency weighting")
    recency.add_argument(
        "--recency-sigma",
        type=float,
        default=60.0,
        metavar="DAYS",
        help=(
            "Gaussian recency width in days; centered on the latest reading "
            "(default: 60)"
        ),
    )
    recency.add_argument(
        "--recency-amplitude",
        type=float,
        default=1.0,
        metavar="FACTOR",
        help=(
            "Gaussian weight above the historical baseline; 1 doubles "
            "today's weight (default: 1)"
        ),
    )

    disp = parser.add_argument_group("display")
    add_display_arguments(
        disp,
        fractional_help=(
            "Display fractional days; simulations use whole-day steps"
        ),
    )

    backtest.add_backtest_arguments(parser)

    args = parser.parse_args()
    args.nsims = backtest.resolve_nsims(args.nsims, args.backtest, 20000)
    if args.min_intervals < 1:
        parser.error("--min-intervals must be at least 1")

    try:
        quantiles = tuple(float(value) for value in args.quantiles.split(","))
    except ValueError:
        parser.error(
            "invalid --quantiles; use comma-separated floats in (0,1)"
        )
    if not all(0 < value < 1 for value in quantiles):
        parser.error("quantiles must be in (0,1)")
    if args.nsims <= 0:
        parser.error("--nsims must be positive")
    if args.max_days <= 0:
        parser.error("--max-days must be positive")
    # Comparisons with NaN are always false, so "<= 0" alone would let NaN
    # through: finiteness is checked explicitly.
    if not math.isfinite(args.recency_sigma) or args.recency_sigma <= 0:
        parser.error("--recency-sigma must be a positive finite number")
    if not math.isfinite(args.recency_amplitude) or args.recency_amplitude < 0:
        parser.error(
            "--recency-amplitude must be a non-negative finite number"
        )
    check_display_arguments(parser, args)
    if args.bins <= 0:
        parser.error("--bins must be positive")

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
        parser.error("specify at least one file: use FILE arguments or -f")

    return Options(
        files=files,
        not_found=not_found,
        multi_file_mode=multi_file_mode,
        nsims=args.nsims,
        max_days=args.max_days,
        seed=args.seed,
        recency_sigma=args.recency_sigma,
        recency_amplitude=args.recency_amplitude,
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


def gaussian_recency_weight(
    age_days: np.ndarray,
    sigma_days: float,
    amplitude: float,
) -> np.ndarray:
    """Return baseline-plus-Gaussian weights for historical day ages."""

    scaled_age = age_days / sigma_days
    return 1.0 + amplitude * np.exp(-0.5 * scaled_age**2)


def build_historical_rates(
    rows: List[Tuple[date, float]],
    recency_sigma: float,
    recency_amplitude: float,
) -> HistoricalRates:
    """Expand non-increasing observation intervals into daily rates."""

    rates: List[float] = []
    days: List[date] = []
    excluded_refills = 0

    for (start_day, start_q), (end_day, end_q) in zip(rows, rows[1:]):
        elapsed = (end_day - start_day).days
        if elapsed <= 0:
            continue
        quantity_used = start_q - end_q
        if quantity_used < 0:
            excluded_refills += 1
            continue
        daily_rate = quantity_used / elapsed
        for offset in range(1, elapsed + 1):
            rates.append(daily_rate)
            days.append(start_day + timedelta(days=offset))

    if not rates:
        empty = np.array([], dtype=float)
        return HistoricalRates(empty, empty, excluded_refills)

    latest_day = rows[-1][0]
    ages = np.array(
        [(latest_day - historical_day).days for historical_day in days],
        dtype=float,
    )
    rate_array = np.array(rates, dtype=float)
    weights = gaussian_recency_weight(
        ages,
        sigma_days=recency_sigma,
        amplitude=recency_amplitude,
    )
    weights /= weights.sum()
    return HistoricalRates(rate_array, weights, excluded_refills)


def simulate_paths(
    quantity_now: float,
    history: HistoricalRates,
    nsims: int,
    max_days: int,
    rng: np.random.Generator,
    record_steps: Optional[np.ndarray] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """Simulate depletion by independently resampling a historical day.

    Returns the hitting times and, for each day in *record_steps*, every
    path's quantity at the end of that day.  Callers must mask emptied
    paths using the hitting times: an emptied path's recorded quantity is
    not meaningful, and days after every path has emptied are left at 0.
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
    hits = np.full(nsims, np.inf, dtype=float)
    if len(history.rates) == 0 or not np.any(history.rates > 0):
        recorded[:] = quantity_now
        return hits, recorded

    quantity = np.full(nsims, quantity_now, dtype=float)
    active = quantity > 0
    hits[~active] = 0.0
    recorded[rows_at_step.get(0, [])] = quantity

    for step in range(1, max_days + 1):
        active_indices = np.flatnonzero(active)
        if len(active_indices) == 0:
            break
        sampled_rates = rng.choice(
            history.rates,
            size=len(active_indices),
            replace=True,
            p=history.weights,
        )
        quantity[active_indices] -= sampled_rates
        newly_hit_indices = active_indices[quantity[active_indices] <= 0.0]
        hits[newly_hit_indices] = float(step)
        active[newly_hit_indices] = False
        recorded[rows_at_step.get(step, [])] = quantity

    return hits, recorded


def simulate_hitting_time(
    quantity_now: float,
    history: HistoricalRates,
    nsims: int,
    max_days: int,
    rng: np.random.Generator,
) -> np.ndarray:
    """Simulate depletion by independently resampling a historical day."""

    hits, _ = simulate_paths(quantity_now, history, nsims, max_days, rng)
    return hits


def make_error_result(label: str, message: str) -> FileResult:
    """Create an error-valued file result."""

    empty = np.array([], dtype=float)
    return FileResult(
        label=label,
        n_rows=0,
        q_now=0.0,
        historical_days=0,
        mean_rate=0.0,
        weighted_mean_rate=0.0,
        excluded_refill_intervals=0,
        hits=empty,
        finite=empty,
        censored=0,
        censored_pct=0.0,
        error=message,
    )


def process_file(
    label: str,
    path: str,
    opt: Options,
    rng: np.random.Generator,
) -> FileResult:
    """Build an empirical history and simulate one input file."""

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

    q_now = rows[-1][1]
    history = build_historical_rates(
        rows,
        recency_sigma=opt.recency_sigma,
        recency_amplitude=opt.recency_amplitude,
    )

    if len(history.rates) > 0:
        mean_rate = float(np.mean(history.rates))
        weighted_mean_rate = float(
            np.average(history.rates, weights=history.weights)
        )
    else:
        mean_rate = 0.0
        weighted_mean_rate = 0.0

    if q_now <= 0:
        empty = np.array([], dtype=float)
        return FileResult(
            label=label,
            n_rows=len(rows),
            q_now=q_now,
            historical_days=len(history.rates),
            mean_rate=mean_rate,
            weighted_mean_rate=weighted_mean_rate,
            excluded_refill_intervals=history.excluded_refill_intervals,
            hits=empty,
            finite=empty,
            censored=0,
            censored_pct=0.0,
            last_date=rows[-1][0],
            ignored_after=ignored_after,
            already_empty=True,
        )

    if len(history.rates) == 0:
        return make_error_result(
            label,
            with_ignored_note(
                "no usable non-increasing date intervals found",
                ignored_after,
                opt.as_of,
            ),
        )

    hits = simulate_hitting_time(
        quantity_now=q_now,
        history=history,
        nsims=opt.nsims,
        max_days=int(simulation_days(opt.max_days, rows[-1][0], opt.as_of)),
        rng=rng,
    )
    finite = hits[np.isfinite(hits)]
    censored = int(np.sum(~np.isfinite(hits)))
    return FileResult(
        label=label,
        n_rows=len(rows),
        q_now=q_now,
        historical_days=len(history.rates),
        mean_rate=mean_rate,
        weighted_mean_rate=weighted_mean_rate,
        excluded_refill_intervals=history.excluded_refill_intervals,
        hits=hits,
        finite=finite,
        censored=censored,
        censored_pct=100.0 * censored / len(hits),
        last_date=rows[-1][0],
        ignored_after=ignored_after,
    )


def print_history_summary(result: FileResult) -> None:
    """Print historical sampling information for a result."""

    print(
        f"Readings: {result.n_rows}"
        f"  |  Current quantity = {result.q_now:.2f}"
        f"  |  Historical days = {result.historical_days}"
    )
    print(
        f"Historical mean rate = {result.mean_rate:.4f}/day"
        f"  |  Recency-weighted mean = "
        f"{result.weighted_mean_rate:.4f}/day"
        f"  |  Refill intervals excluded = "
        f"{result.excluded_refill_intervals}"
    )


def print_simulation_notes(view: OffsetForecast, opt: Options) -> None:
    """Print censoring notes shared by single and multi-file reports."""

    if view.censored:
        print(censored_note(view, opt.fractional))


def print_single(result: FileResult, opt: Options) -> None:
    """Print the full single-file report."""

    if result.error:
        sys.exit(f"ERROR: {result.error}")

    print("=== Time-to-Empty Forecast (Empirical daily-rate Monte Carlo) ===")
    print_history_summary(result)
    print(
        f"Recency weighting: sigma={opt.recency_sigma:.1f} days"
        f"  |  amplitude={opt.recency_amplitude:.2f}"
    )

    if result.already_empty:
        print_ignored_note(result, opt)
        print(
            "Already empty (last observed value is 0); no forecast produced."
        )
        return

    view = result_view(result, opt)
    print(
        f"Simulations: {opt.nsims}"
        f"  |  step=1 day"
        f"  |  horizon={opt.max_days} days from as-of date"
    )
    print(as_of_text(view))
    print_simulation_notes(view, opt)
    if len(view.finite) == 0:
        print(
            "No depletion expected within the chosen horizon "
            "given the historical daily rates."
        )
        return

    print(
        "Quantiles:",
        offset_quantile_text(view, opt.quantiles, opt.fractional),
    )
    print(
        offset_histogram(
            view, opt.bins, opt.hist_min, opt.auto_size, opt.fractional
        )
    )
    print("\n" + offset_summary_text(view, opt.fractional))


def print_file_section(result: FileResult, opt: Options) -> None:
    """Print one file section in multi-file mode."""

    print(section_header(result.label))
    if result.error:
        print(f"ERROR: {result.error}\n")
        return
    print_history_summary(result)
    if result.already_empty:
        print_ignored_note(result, opt)
        print("Already empty (last observed value is 0).\n")
        return
    view = result_view(result, opt)
    print(as_of_text(view))
    print_simulation_notes(view, opt)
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


def make_forecaster(opt: Options) -> backtest.Forecaster:
    """Return this model's forecast function for the backtest."""

    def forecast(rows, leads, rng):
        history = build_historical_rates(
            rows,
            recency_sigma=opt.recency_sigma,
            recency_amplitude=opt.recency_amplitude,
        )
        hits, recorded = simulate_paths(
            quantity_now=rows[-1][1],
            history=history,
            nsims=opt.nsims,
            max_days=opt.max_days,
            rng=rng,
            record_steps=leads,
        )
        emptied = hits[None, :] <= leads[:, None]
        readings = np.where(emptied, 0.0, np.maximum(recorded, 0.0))
        return backtest.Forecast(hits=hits, readings=readings)

    return forecast


def main() -> None:
    """Run the empirical forecast CLI."""

    opt = parse_args()
    rng = np.random.default_rng(opt.seed)

    if opt.backtest:
        sys.exit(
            backtest.run_cli(
                backtest_series(opt),
                lambda: make_forecaster(opt),
                "empirical daily-rate bootstrap",
                opt.min_intervals,
                opt.max_days,
                rng,
                f"Backtest model: recency sigma={opt.recency_sigma:.1f} d"
                f"  amplitude={opt.recency_amplitude:.2f}"
                f"  |  simulations={opt.nsims}  step=1 d"
                f"  horizon={opt.max_days} d",
            )
        )
    results = [
        process_file(label, path, opt, rng) for label, path in opt.files
    ]
    results.extend(
        make_error_result(name, f"no series matching {name!r} found")
        for name in opt.not_found
    )

    if opt.multi_file_mode:
        print(
            f"Model: empirical daily-rate bootstrap"
            f"  |  recency sigma={opt.recency_sigma:.1f} d"
            f"  amplitude={opt.recency_amplitude:.2f}"
        )
        print(
            f"Simulations: {opt.nsims}"
            f"  |  step=1 d"
            f"  |  horizon={opt.max_days} d from as-of date\n"
        )
        for result in results:
            print_file_section(result, opt)
        print_summary_table(results, opt)
    else:
        print_single(results[0], opt)

    if any(result.error for result in results):
        sys.exit(1)


if __name__ == "__main__":
    main()
