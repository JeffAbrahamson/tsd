"""Backtest time-to-empty forecasts against what later happened.

The method, and the reasons for each choice, are in docs/time-to-empty.md
under "Backtesting the forecasts".
"""

from __future__ import annotations

import argparse
import math
from dataclasses import dataclass
from datetime import date
from typing import Callable, List, Optional, Sequence, Tuple

import numpy as np

# A module reference, not a name: time_to_empty imports this module while
# it is still being defined.
from . import time_to_empty

Rows = List[Tuple[date, float]]

BACKTEST_NSIMS = 2000
DEFAULT_MIN_INTERVALS = 3
BOOTSTRAP_SAMPLES = 1000
# Fewer blocks than this make bootstrap intervals unreliable.
MIN_RELIABLE_BLOCKS = 5
LEAD_BANDS = ((1, 7), (8, 30), (31, math.inf))
QUANTITY_LEAD_FACTOR = 2
# Scoring cost grows with readings per origin; beyond this many, an even
# thinning across lead times is scored.  The choice ignores the outcome.
MAX_SCORED_READINGS = 200
COVERAGE_BANDS = ((0.25, 0.75), (0.10, 0.90))
PIT_BINS = 10


@dataclass
class Forecast:
    """One forecast, made at an origin from the readings up to it.

    *hits* are days from the origin, infinite for paths that do not empty
    within the horizon.  *readings* has one row per requested lead time:
    the reading each path predicts on that day, clipped at zero.
    """

    hits: np.ndarray
    readings: np.ndarray


Forecaster = Callable[[Rows, np.ndarray, np.random.Generator], Forecast]


@dataclass
class Outcome:
    """What happened after an origin, in days after it.

    The series ran out in ``(lower, upper]``.  When it had not run out by
    the end of the data, *upper* is infinite and *lower* is the last
    reading.
    """

    lower: float
    upper: float

    @property
    def resolved(self) -> bool:
        return math.isfinite(self.upper)

    def text(self) -> str:
        if self.resolved:
            return f"({self.lower:g}, {self.upper:g}]"
        return f">{self.lower:g}"


@dataclass
class OriginResult:
    """Scores for the forecast made at one origin."""

    origin: date
    quantity: float
    median: float
    low80: float
    high80: float
    outcome: Outcome
    log_score: float
    pit: float
    coverage: Tuple[float, float]
    leads: np.ndarray
    crps: np.ndarray
    quantity_pit: np.ndarray
    quantity_coverage: np.ndarray


@dataclass
class Interval:
    """A bootstrap interval for a mean."""

    low: float
    high: float
    reliable: bool


@dataclass
class BandSummary:
    """Quantity scores for one band of lead times."""

    label: str
    readings: int
    origins: int
    crps: float
    pit: float
    coverage: Tuple[float, float]


@dataclass
class Summary:
    """Aggregate scores over the origins of one series."""

    origins: int
    resolved: int
    cutoff: float
    first: date
    last: date
    block_days: int
    blocks: int
    log_score: float
    log_score_ci: Optional[Interval]
    pit: float
    pit_ci: Optional[Interval]
    coverage: Tuple[float, float]
    pit_all: np.ndarray
    pit_resolved: np.ndarray
    crps: Optional[float]
    crps_ci: Optional[Interval]
    bands: List[BandSummary]


def add_backtest_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the backtest options shared by both commands."""

    group = parser.add_argument_group("backtest")
    group.add_argument(
        "--backtest",
        action="store_true",
        help=(
            "Score the forecasts this command would have made at each past "
            "reading against what happened next; see docs/time-to-empty.md"
        ),
    )
    group.add_argument(
        "--min-intervals",
        type=int,
        default=DEFAULT_MIN_INTERVALS,
        help=(
            "With --backtest, the usable intervals needed before a reading "
            f"can be a forecast origin (default: {DEFAULT_MIN_INTERVALS})"
        ),
    )


def resolve_nsims(nsims: Optional[int], backtest: bool, default: int) -> int:
    """Return --nsims, defaulting lower for a backtest's many forecasts."""

    if nsims is not None:
        return nsims
    return BACKTEST_NSIMS if backtest else default


def usable_intervals(rows: Rows) -> int:
    """Count positive-length intervals in which the quantity did not rise."""

    return sum(
        1
        for (start_day, start_q), (end_day, end_q) in zip(rows, rows[1:])
        if (end_day - start_day).days > 0 and end_q <= start_q
    )


def no_refill_readings(rows: Rows, origin_index: int) -> Rows:
    """Return the readings after an origin with every later refill undone.

    Each rise between consecutive readings is subtracted from that reading
    and every later one, which leaves the quantity there would have been
    without the refill.  The result can go negative.
    """

    adjusted: Rows = []
    removed = 0.0
    previous = rows[origin_index][1]
    for day, quantity in rows[origin_index + 1 :]:
        if quantity > previous:
            removed += quantity - previous
        adjusted.append((day, quantity - removed))
        previous = quantity
    return adjusted


def origin_outcome(origin: date, adjusted: Rows) -> Outcome:
    """Classify what happened after *origin* in the no-refill readings."""

    lower = 0.0
    for day, quantity in adjusted:
        lead = float((day - origin).days)
        if quantity <= 0.0:
            return Outcome(lower, lead)
        lower = max(lower, lead)
    return Outcome(lower, math.inf)


def quantity_observations(
    origin: date, adjusted: Rows, horizon: float
) -> Tuple[np.ndarray, np.ndarray]:
    """Return lead days and clipped no-refill readings to score.

    Readings on the origin's own day carry no forecast, and readings past
    the horizon were not simulated.  Of several readings on one day, the
    last is used.
    """

    by_lead = {}
    for day, quantity in adjusted:
        lead = (day - origin).days
        if 1 <= lead <= horizon:
            by_lead[lead] = max(quantity, 0.0)
    leads = np.array(sorted(by_lead), dtype=int)
    values = np.array([by_lead[lead] for lead in leads], dtype=float)
    return leads, values


def clamp_probability(probability: float, nsims: int) -> float:
    """Keep a simulated probability away from 0 and 1 (see the docs)."""

    return min(max(probability, 1.0 / (nsims + 1)), nsims / (nsims + 1))


def hitting_pit_interval(
    hits: np.ndarray, outcome: Outcome, horizon: float = math.inf
) -> Tuple[float, float]:
    """Return the CDF values that bracket the observed hitting time.

    Beyond the horizon the forecast does not say when its censored paths
    would empty, so its CDF there is only known to lie between its value
    at the horizon and 1, and the bracket widens to match.
    """

    low = float(np.mean(hits <= min(outcome.lower, horizon)))
    if not outcome.resolved or outcome.upper > horizon:
        return low, 1.0
    return low, float(np.mean(hits <= outcome.upper))


def reading_pit_interval(
    samples: np.ndarray, value: float
) -> Tuple[float, float]:
    """Return the CDF values that bracket a rounded reading.

    A reading y > 0 stands for a quantity in [y - 1/2, y + 1/2), and a
    reading of 0 for one below 1/2.
    """

    upper = float(np.mean(samples < value + 0.5))
    if value <= 0.0:
        return 0.0, upper
    return float(np.mean(samples < value - 0.5)), upper


def randomised_pit(low: float, high: float, rng: np.random.Generator) -> float:
    """Draw a PIT value uniformly from the interval the outcome allows."""

    if high <= low:
        return low
    return float(rng.uniform(low, high))


def expected_coverage(
    low: float, high: float, band: Tuple[float, float]
) -> float:
    """Return the expected chance that the PIT lies inside *band*.

    Censored outcomes only bound the PIT, so the hit is counted as the
    fraction of the allowed interval inside the band, which averages to the
    nominal coverage when the forecast is calibrated.
    """

    if high <= low:
        return float(band[0] <= low <= band[1])
    overlap = min(high, band[1]) - max(low, band[0])
    return max(overlap, 0.0) / (high - low)


def crps(samples: np.ndarray, value: float) -> float:
    """Return the CRPS of an ensemble forecast for one observation.

    Uses E|X - y| - E|X - X'| / 2, with the second term computed from the
    sorted ensemble in O(n log n).
    """

    ordered = np.sort(samples)
    count = len(ordered)
    ranks = np.arange(1, count + 1)
    spread = np.sum((2 * ranks - count - 1) * ordered) / count**2
    return float(np.mean(np.abs(ordered - value)) - spread)


def score_origin(
    rows: Rows,
    origin_index: int,
    forecaster: Forecaster,
    lead_limit: float,
    rng: np.random.Generator,
    horizon: float = math.inf,
) -> OriginResult:
    """Make the forecast at one origin and score it.

    Quantity readings are scored up to *lead_limit* days after the origin.
    """

    origin, quantity = rows[origin_index]
    adjusted = no_refill_readings(rows, origin_index)
    outcome = origin_outcome(origin, adjusted)
    leads, values = quantity_observations(origin, adjusted, lead_limit)
    if len(leads) > MAX_SCORED_READINGS:
        keep = np.unique(
            np.linspace(0, len(leads) - 1, MAX_SCORED_READINGS).astype(int)
        )
        leads, values = leads[keep], values[keep]
    forecast = forecaster(rows[: origin_index + 1], leads, rng)
    hits = forecast.hits
    nsims = len(hits)

    low, high = hitting_pit_interval(hits, outcome, horizon)
    log_score = -math.log(clamp_probability(high - low, nsims))
    pit = randomised_pit(low, high, rng)
    coverage = tuple(expected_coverage(low, high, b) for b in COVERAGE_BANDS)
    median, low80, high80 = time_to_empty.censored_quantiles(
        hits, (0.5, 0.1, 0.9)
    )

    scores = []
    pits = []
    covers = []
    for samples, value in zip(forecast.readings, values):
        scores.append(crps(samples, value))
        q_low, q_high = reading_pit_interval(samples, value)
        pits.append(randomised_pit(q_low, q_high, rng))
        covers.append(
            [expected_coverage(q_low, q_high, b) for b in COVERAGE_BANDS]
        )

    return OriginResult(
        origin=origin,
        quantity=quantity,
        median=float(median),
        low80=float(low80),
        high80=float(high80),
        outcome=outcome,
        log_score=log_score,
        pit=pit,
        coverage=(coverage[0], coverage[1]),
        leads=leads,
        crps=np.array(scores, dtype=float),
        quantity_pit=np.array(pits, dtype=float),
        quantity_coverage=np.array(covers, dtype=float).reshape(-1, 2),
    )


def origin_indices(rows: Rows, min_intervals: int) -> List[int]:
    """Return the readings that can serve as forecast origins.

    An origin needs a positive reading (the commands make no forecast
    for an empty series), enough usable intervals to fit the model, and a
    later reading to compare with.  A reading followed by another on the
    same day is not an origin: the later one supersedes it, and the
    forecasts, which work in whole days, could not anticipate it.
    """

    indices = []
    for index, (day, quantity) in enumerate(rows):
        if quantity <= 0.0:
            continue
        later_days = [later for later, _ in rows[index + 1 :]]
        if day in later_days or not later_days:
            continue
        if usable_intervals(rows[: index + 1]) < min_intervals:
            continue
        indices.append(index)
    return indices


@dataclass
class SeriesBacktest:
    """The scored origins of one series and the lengths used to score them.

    *cutoff* is the last lead time at which quantity readings were scored,
    and *block_days* the bootstrap block length: the typical time to
    empty, or the span of the origins when that is beyond the horizon.
    """

    results: List[OriginResult]
    cutoff: float
    block_days: int


def run_backtest(
    rows: Rows,
    forecaster: Forecaster,
    min_intervals: int,
    horizon: float,
    rng: np.random.Generator,
) -> SeriesBacktest:
    """Forecast from every usable origin and score each forecast.

    Quantity scores stop at QUANTITY_LEAD_FACTOR times the typical time to
    empty.  Later readings are almost all zero for every forecast, so they
    say little about forecast quality but would dominate the averages.
    The cut-off is one number for the whole series, taken from the
    forecasts rather than from any outcome, so it does not select readings
    by what happened.
    """

    indices = origin_indices(rows, min_intervals)
    if not indices:
        return SeriesBacktest([], 0.0, 1)
    # The cut-off must be fixed before any reading is scored, so a first
    # pass forecasts every origin without recording readings.  It repeats
    # the simulations, roughly doubling the cost of a backtest.
    no_leads = np.array([], dtype=int)
    medians = [
        float(
            time_to_empty.censored_quantiles(
                forecaster(rows[: index + 1], no_leads, rng).hits, (0.5,)
            )[0]
        )
        for index in indices
    ]
    typical = typical_days(medians)
    span = (rows[indices[-1]][0] - rows[indices[0]][0]).days
    if math.isfinite(typical):
        cutoff = min(horizon, QUANTITY_LEAD_FACTOR * typical)
        block_days = max(1, int(typical))
    else:
        cutoff = horizon
        block_days = span + 1
    results = [
        score_origin(rows, index, forecaster, cutoff, rng, horizon)
        for index in indices
    ]
    return SeriesBacktest(results, cutoff, block_days)


def typical_days(medians: Sequence[float]) -> float:
    """Return the median of the forecast medians: the typical time to empty.

    Medians beyond the horizon are infinite and count as the largest, so
    the result is infinite when most forecasts do not empty in time.
    """

    median = float(np.median(np.asarray(medians, dtype=float)))
    return float(round(median)) if math.isfinite(median) else math.inf


def block_count(span_days: float, block_days: int) -> int:
    """Return how many whole blocks fit in the span of the origins."""

    return int(span_days // block_days)


def moving_block_interval(
    days: np.ndarray,
    values: np.ndarray,
    block_days: int,
    rng: np.random.Generator,
    samples: int = BOOTSTRAP_SAMPLES,
) -> Interval:
    """Return a 95% moving-block bootstrap interval for the mean.

    A block is every origin within *block_days* of a randomly chosen
    origin.  Blocks are drawn until they hold as many values as the data,
    which keeps the correlation between nearby origins in each resample.
    """

    count = len(values)
    blocks = [
        np.flatnonzero((days >= start) & (days < start + block_days))
        for start in days
    ]
    means = np.empty(samples)
    for sample in range(samples):
        chosen: List[np.ndarray] = []
        total = 0
        while total < count:
            block = blocks[rng.integers(len(blocks))]
            chosen.append(block)
            total += len(block)
        indices = np.concatenate(chosen)[:count]
        means[sample] = values[indices].mean()
    low, high = np.percentile(means, [2.5, 97.5])
    span = days.max() - days.min()
    reliable = block_count(span, block_days) >= MIN_RELIABLE_BLOCKS
    return Interval(float(low), float(high), reliable)


def lead_band_label(band: Tuple[float, float]) -> str:
    """Return a label such as "1–7 d" or ">30 d"."""

    low, high = band
    if math.isinf(high):
        return f">{low - 1:g} d"
    return f"{low:g}–{high:g} d"


def summarise_bands(results: Sequence[OriginResult]) -> List[BandSummary]:
    """Summarise quantity scores by lead time, averaging within origins."""

    bands = []
    for band in LEAD_BANDS:
        crps_means = []
        pit_means = []
        cover_means = []
        readings = 0
        for result in results:
            mask = (result.leads >= band[0]) & (result.leads <= band[1])
            if not np.any(mask):
                continue
            readings += int(mask.sum())
            crps_means.append(result.crps[mask].mean())
            pit_means.append(result.quantity_pit[mask].mean())
            cover_means.append(result.quantity_coverage[mask].mean(axis=0))
        if not crps_means:
            continue
        cover = np.mean(cover_means, axis=0)
        bands.append(
            BandSummary(
                label=lead_band_label(band),
                readings=readings,
                origins=len(crps_means),
                crps=float(np.mean(crps_means)),
                pit=float(np.mean(pit_means)),
                coverage=(float(cover[0]), float(cover[1])),
            )
        )
    return bands


def summarise(run: SeriesBacktest, rng: np.random.Generator) -> Summary:
    """Aggregate the scores of one series, with bootstrap intervals."""

    results = run.results
    block_days = run.block_days
    days = np.array([r.origin.toordinal() for r in results], dtype=float)
    log_scores = np.array([r.log_score for r in results])
    pits = np.array([r.pit for r in results])
    resolved = np.array([r.outcome.resolved for r in results])
    coverage = np.mean([r.coverage for r in results], axis=0)

    with_readings = [r for r in results if len(r.crps)]
    crps_means = np.array([r.crps.mean() for r in with_readings])
    if len(with_readings) > 1:
        crps_days = np.array(
            [r.origin.toordinal() for r in with_readings], dtype=float
        )
        crps_ci = moving_block_interval(crps_days, crps_means, block_days, rng)
    else:
        crps_ci = None

    many = len(results) > 1
    return Summary(
        origins=len(results),
        resolved=int(resolved.sum()),
        cutoff=run.cutoff,
        first=results[0].origin,
        last=results[-1].origin,
        block_days=block_days,
        blocks=block_count(
            (results[-1].origin - results[0].origin).days, block_days
        ),
        log_score=float(log_scores.mean()),
        log_score_ci=(
            moving_block_interval(days, log_scores, block_days, rng)
            if many
            else None
        ),
        pit=float(pits.mean()),
        pit_ci=(
            moving_block_interval(days, pits, block_days, rng)
            if many
            else None
        ),
        coverage=(float(coverage[0]), float(coverage[1])),
        pit_all=pit_counts(pits),
        pit_resolved=pit_counts(pits[resolved]),
        crps=float(crps_means.mean()) if len(crps_means) else None,
        crps_ci=crps_ci,
        bands=summarise_bands(results),
    )


def pit_counts(pits: np.ndarray) -> np.ndarray:
    """Count PIT values in equal bins over [0, 1]."""

    counts, _ = np.histogram(pits, bins=PIT_BINS, range=(0.0, 1.0))
    return counts


def fmt_interval(interval: Optional[Interval], digits: int) -> str:
    """Format a bootstrap interval, flagging an unreliable one."""

    if interval is None:
        return ""
    text = f"95% CI {interval.low:.{digits}f} to {interval.high:.{digits}f}"
    if not interval.reliable:
        text += " (unreliable: too few blocks)"
    return text


def fmt_days(value: float) -> str:
    """Format a forecast day count; infinite means beyond the horizon."""

    if math.isfinite(value):
        return f"{int(math.floor(value + 0.5))}"
    return "never"


def histogram_lines(
    left: np.ndarray, right: np.ndarray, width: int = 20
) -> List[str]:
    """Render two PIT histograms side by side."""

    peak = max(int(left.max(initial=0)), int(right.max(initial=0)), 1)
    lines = []
    for index in range(PIT_BINS):
        low = index / PIT_BINS
        high = (index + 1) / PIT_BINS
        bars = []
        for counts in (left, right):
            length = int(round(width * counts[index] / peak))
            bars.append(f"{'█' * length:<{width}s} {counts[index]:>4d}")
        lines.append(f"    {low:.1f}–{high:.1f} | {bars[0]}  | {bars[1]}")
    return lines


def summary_lines(summary: Summary) -> List[str]:
    """Render the summary of one series."""

    unresolved = summary.origins - summary.resolved
    lines = [
        f"Origins: {summary.origins} forecasts from "
        f"{summary.first.isoformat()} to {summary.last.isoformat()}; "
        f"{summary.resolved} ran out, {unresolved} not yet "
        f"({100.0 * unresolved / summary.origins:.0f}%)",
        f"Bootstrap blocks: {summary.block_days} days; the origins span "
        f"{summary.blocks} such blocks",
        "",
        "Time to empty:",
        f"  Mean log score  {summary.log_score:6.2f} nats  "
        f"{fmt_interval(summary.log_score_ci, 2)}",
        f"  Mean PIT        {summary.pit:6.2f}       "
        f"{fmt_interval(summary.pit_ci, 2)}",
        "                  (0.5 if unbiased; lower: ran out earlier than "
        "forecast)",
        f"  Coverage        50% interval {100 * summary.coverage[0]:.0f}%,"
        f"  80% interval {100 * summary.coverage[1]:.0f}%",
        "  PIT histogram   all origins            | ran out only",
    ]
    lines.extend(histogram_lines(summary.pit_all, summary.pit_resolved))
    if summary.bands:
        lines += [
            "",
            "Quantity at later readings, up to "
            f"{summary.cutoff:g} days after each origin",
            "(CRPS in the series' units; lower is better):",
            "  Lead      readings  origins      CRPS  mean PIT    50%    80%",
        ]
        for band in summary.bands:
            lines.append(
                f"  {band.label:<8s}  {band.readings:>8d}  {band.origins:>7d}"
                f"  {band.crps:>8.2f}  {band.pit:>8.2f}"
                f"  {100 * band.coverage[0]:>4.0f}%"
                f"  {100 * band.coverage[1]:>4.0f}%"
            )
        if summary.crps is not None:
            lines.append(
                f"  All lead times: mean CRPS {summary.crps:.2f}  "
                f"{fmt_interval(summary.crps_ci, 2)}"
            )
    return lines


def origin_lines(results: Sequence[OriginResult]) -> List[str]:
    """Render one line per forecast origin."""

    lines = [
        "Origin       Quantity  Median  80% interval  Ran out in   PIT"
        "  Log score   CRPS",
    ]
    for r in results:
        interval = f"{fmt_days(r.low80)} to {fmt_days(r.high80)}"
        crps_text = f"{r.crps.mean():6.2f}" if len(r.crps) else "     —"
        lines.append(
            f"{r.origin.isoformat()}  {r.quantity:>8g}  "
            f"{fmt_days(r.median):>6s}  {interval:>12s}  "
            f"{r.outcome.text():>10s}  {r.pit:4.2f}  {r.log_score:9.2f}"
            f"  {crps_text}"
        )
    return lines


def pooled_lines(all_results: Sequence[Sequence[OriginResult]]) -> List[str]:
    """Render calibration pooled over every series.

    CRPS is left out: it is in each series' own units.
    """

    pooled = [r for results in all_results for r in results]
    if not pooled:
        return []
    pits = np.array([r.pit for r in pooled])
    resolved = np.array([r.outcome.resolved for r in pooled])
    coverage = np.mean([r.coverage for r in pooled], axis=0)
    series = sum(1 for results in all_results if results)
    lines = [
        f"=== Backtest: all series pooled ({series} series, "
        f"{len(pooled)} origins, {int(resolved.sum())} ran out) ===",
        f"  Mean log score  {np.mean([r.log_score for r in pooled]):6.2f} "
        "nats",
        f"  Mean PIT        {pits.mean():6.2f}",
        f"  Coverage        50% interval {100 * coverage[0]:.0f}%,"
        f"  80% interval {100 * coverage[1]:.0f}%",
        "  PIT histogram   all origins            | ran out only",
    ]
    lines.extend(histogram_lines(pit_counts(pits), pit_counts(pits[resolved])))
    return lines


def no_origins_message(min_intervals: int) -> str:
    """Explain why a series has no forecast origins."""

    return (
        "No forecast origins: an origin needs a positive reading, at least "
        f"{min_intervals} usable interval(s) before it and a later reading."
    )


def report(
    label: str,
    model: str,
    run: SeriesBacktest,
    min_intervals: int,
    rng: np.random.Generator,
    detail: bool,
) -> List[str]:
    """Render the backtest report for one series."""

    lines = [f"=== Backtest: {label} ({model}) ==="]
    if not run.results:
        return lines + [no_origins_message(min_intervals), ""]
    lines += summary_lines(summarise(run, rng))
    if detail:
        lines += [""] + origin_lines(run.results)
    return lines + [""]


def run_cli(
    series: Sequence[Tuple[str, Optional[Rows], Optional[str], str]],
    make_forecaster: Callable[[], Forecaster],
    model: str,
    min_intervals: int,
    horizon: float,
    rng: np.random.Generator,
    settings: str,
) -> int:
    """Backtest each series, print the reports and return an exit status.

    *series* holds ``(label, rows, error, note)`` for each requested
    series, where *note* is printed before its report when not empty.
    Each series gets its own forecaster, so nothing a forecaster keeps
    between calls can leak from one series into another.
    """

    print(settings)
    print()
    all_results = []
    failed = False
    detail = len(series) == 1
    for label, rows, error, note in series:
        if error is not None or rows is None:
            print(f"=== Backtest: {label} ({model}) ===")
            print(f"ERROR: {error}\n")
            failed = True
            continue
        if note:
            print(f"Note: {note}.")
        run = run_backtest(
            rows, make_forecaster(), min_intervals, horizon, rng
        )
        all_results.append(run.results)
        print("\n".join(report(label, model, run, min_intervals, rng, detail)))
    if len(series) > 1:
        print("\n".join(pooled_lines(all_results)))
    return 1 if failed else 0
