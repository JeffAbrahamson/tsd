"""Seasonal scatter plot CLI for TSD data files."""

from __future__ import annotations

import argparse
import calendar
import datetime as dt
import math
from dataclasses import dataclass
from typing import Dict, Iterable, List, Sequence, Tuple

import matplotlib.pyplot as plt
import numpy as np
import seaborn as sns
from matplotlib.ticker import MaxNLocator

from tsd.cli import SERIES_DIR_HELP

from .cli import (
    PrefixMatchError,
    SidecarOption,
    add_output_argument,
    format_title,
    parse_config_bool,
    parse_filespec,
    prepare_output,
    resolve_prefix,
    resolve_sidecar_options,
    resolve_tsd_dir,
    show_or_save,
    sum_series,
    warn_about_sidecars,
)
from .series import SeriesData, load_plot_series, reading_dates

PERIODS = {"year", "month", "week"}
HEATMAP_MODES = {"sum", "mean", "count"}
HEATMAP_STYLES = {"seasonal", "evolving"}
WEEKDAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
DEFAULT_MIN_SIZE = 5.0
DEFAULT_MAX_SIZE = 16.0
DEFAULT_HEATMAP_ALPHA = 0.35
DEFAULT_HEATMAP_SIGMA = {
    "year": 10.0,
    "month": 2.0,
    "week": 0.75,
}
DEFAULT_HEATMAP_SIGMA_Y = 0.75
HELP_OVERVIEW = """\
Plot repeated-season views of TSD time series to spot seasonal structure.

The x-axis shows position within a repeated period such as year, month, or
week. The y-axis stacks rows by year-like buckets, so repeated vertical bands
indicate stable seasonality while diagonal trends can reveal drift over time.

`--diff` and `--no-diff` control whether inputs are interpreted as cumulative
readings or direct values. Unlike `tsd-plot`, this command has no `--view`
option: cumulative inputs are always displayed as inferred usage because raw
cumulative readings do not have a useful seasonal interpretation.

For cumulative inputs, `--sum` adds inferred daily rates only on dates where
every series has non-reset coverage. Source intervals and their midpoint
observations remain visible; hollow squares identify the aggregate estimate.

Option groups:
  input and grouping   choose files, period, and summation behaviour
  point appearance     control title, color, dot size, and dot opacity
  heatmap overlay      add a smoothed background to emphasise seasonal zones
  reference guides     control month-boundary guide lines in year view
  diagnostics          print resolved settings and data summaries
"""


@dataclass(frozen=True)
class PeriodPoint:
    """A plotted point located within a repeated time period."""

    row_key: str
    x_value: float


@dataclass(frozen=True)
class CumulativeAggregation:
    """A strict shared-coverage aggregate of cumulative usage series."""

    series: SeriesData
    candidate_days: int
    shared_days: int
    excluded_days: int
    reset_days: int


def interval_dates(start: dt.date, end: dt.date) -> Iterable[dt.date]:
    """Yield calendar dates in the half-open interval ``[start, end)``."""
    date = start
    while date < end:
        yield date
        date += dt.timedelta(days=1)


def aggregate_cumulative_usage(
    series_list: Sequence[SeriesData],
) -> CumulativeAggregation:
    """Sum inferred daily rates where every cumulative series has support."""
    if not series_list or not all(item.diff_enabled for item in series_list):
        raise ValueError("cumulative aggregation requires cumulative inputs")

    supported_by_series: List[Dict[dt.date, float]] = []
    candidate_dates: set[dt.date] = set()
    reset_dates: set[dt.date] = set()
    for series in series_list:
        supported: Dict[dt.date, float] = {}
        for interval in series.usage_intervals:
            for date in interval_dates(interval.start, interval.end):
                candidate_dates.add(date)
                if interval.reset:
                    reset_dates.add(date)
                else:
                    supported[date] = interval.rate
        supported_by_series.append(supported)

    shared_dates = set(supported_by_series[0])
    for supported in supported_by_series[1:]:
        shared_dates.intersection_update(supported)

    points = [
        (date, sum(supported[date] for supported in supported_by_series))
        for date in sorted(shared_dates)
    ]
    aggregate = SeriesData(
        label="sum (inferred daily)",
        filename="sum",
        points=points,
    )
    return CumulativeAggregation(
        series=aggregate,
        candidate_days=len(candidate_dates),
        shared_days=len(shared_dates),
        excluded_days=len(candidate_dates - shared_dates),
        reset_days=len(reset_dates),
    )


def is_leap_year(year: int) -> bool:
    """Return whether *year* is a leap year."""
    return calendar.isleap(year)


def period_point(date: dt.date, period: str) -> PeriodPoint:
    """Map a date to its seasonal row and x-axis position."""
    if period == "year":
        return PeriodPoint(
            row_key=str(date.year),
            x_value=float(date.timetuple().tm_yday - 1),
        )
    if period == "month":
        return PeriodPoint(
            row_key=f"{date.year:04d}-{date.month:02d}",
            x_value=float(date.day - 1),
        )
    if period == "week":
        iso_year, iso_week, iso_day = date.isocalendar()
        return PeriodPoint(
            row_key=f"{iso_year:04d}-W{iso_week:02d}",
            x_value=float(iso_day - 1),
        )
    raise ValueError(f"Unsupported period {period!r}")


def project_series_to_period(
    series: SeriesData, period: str
) -> List[Tuple[str, float, float]]:
    """Project a series into repeated-period plotting coordinates."""
    projected: List[Tuple[str, float, float]] = []
    for date, value in series.sorted_points():
        point = period_point(date, period)
        projected.append((point.row_key, point.x_value, value))
    return projected


def project_usage_coverage_to_period(
    series: SeriesData, period: str
) -> List[Tuple[str, float, float]]:
    """Project every day covered by usage intervals into seasonal space."""
    if not series.diff_enabled:
        return project_series_to_period(series, period)

    projected: List[Tuple[str, float, float]] = []
    for interval in series.usage_intervals:
        for date in interval_dates(interval.start, interval.end):
            point = period_point(date, period)
            projected.append((point.row_key, point.x_value, interval.rate))
    return projected


def project_usage_segments(
    series: SeriesData, period: str
) -> List[Tuple[str, float, float]]:
    """Split usage intervals into drawable segments at seasonal boundaries."""
    segments: List[Tuple[str, float, float]] = []
    for interval in series.usage_intervals:
        row_key: str | None = None
        start_x = 0.0
        previous_x = 0.0
        for date in interval_dates(interval.start, interval.end):
            point = period_point(date, period)
            if row_key is None:
                row_key = point.row_key
                start_x = point.x_value
            elif point.row_key != row_key or point.x_value != previous_x + 1:
                segments.append((row_key, start_x - 0.5, previous_x + 0.5))
                row_key = point.row_key
                start_x = point.x_value
            previous_x = point.x_value
        if row_key is not None:
            segments.append((row_key, start_x - 0.5, previous_x + 0.5))
    return segments


def size_map(
    values: Sequence[float], min_diameter: float, max_diameter: float
) -> List[float]:
    """Map values to matplotlib scatter areas using diameter bounds."""
    if not values:
        return []
    if min_diameter <= 0 or max_diameter <= 0:
        raise ValueError("Point sizes must be positive")
    if min_diameter > max_diameter:
        raise ValueError("Minimum point size cannot exceed maximum")

    low = min(values)
    high = max(values)
    if high == low:
        diameter = (min_diameter + max_diameter) / 2.0
        return [diameter**2 for _ in values]

    areas: List[float] = []
    for value in values:
        ratio = (value - low) / (high - low)
        diameter = min_diameter + ratio * (max_diameter - min_diameter)
        areas.append(diameter**2)
    return areas


def resolve_size_bounds(
    min_size: float | None, max_size: float | None
) -> Tuple[float, float]:
    """Resolve point-size bounds while keeping one-sided overrides valid."""
    resolved_min = DEFAULT_MIN_SIZE if min_size is None else min_size
    resolved_max = DEFAULT_MAX_SIZE if max_size is None else max_size

    if (
        min_size is not None
        and max_size is None
        and resolved_min > resolved_max
    ):
        resolved_max = resolved_min
    if (
        max_size is not None
        and min_size is None
        and resolved_max < resolved_min
    ):
        resolved_min = resolved_max

    return resolved_min, resolved_max


def period_span(period: str, year_length: int) -> int:
    """Return the horizontal span for the chosen period."""
    if period == "year":
        return year_length
    if period == "month":
        return 31
    if period == "week":
        return 7
    raise ValueError(f"Unsupported period {period!r}")


def resolve_heatmap_sigma(period: str, sigma: float | None) -> float:
    """Return the smoothing width for the seasonal heatmap."""
    if sigma is not None:
        return sigma
    return DEFAULT_HEATMAP_SIGMA[period]


def gaussian_weight(distance: float, sigma: float) -> float:
    """Return a Gaussian kernel weight for *distance* and *sigma*."""
    return math.exp(-((distance**2) / (2.0 * sigma**2)))


def normalize_signal(values: Sequence[float]) -> List[float]:
    """Scale a signal to the range 0..1."""
    if not values:
        return []
    high = max(values)
    if high <= 0:
        return [0.0 for _ in values]
    return [value / high for value in values]


def heatmap_numerator_term(mode: str, weight: float, value: float) -> float:
    """Return the numerator contribution for one point."""
    if mode == "count":
        return weight
    if mode in {"sum", "mean"}:
        return weight * value
    raise ValueError(f"Unsupported heatmap mode {mode!r}")


def compute_heatmap_signal(  # noqa: CCR001
    projected: Sequence[Tuple[str, float, float]],
    *,
    span: int,
    mode: str,
    sigma: float,
) -> List[float]:
    """Compute a smoothed seasonal heatmap signal across the x-axis."""
    if not projected:
        return [0.0 for _ in range(span)]

    if sigma <= 0:
        raise ValueError("Heatmap sigma must be positive")

    numerator = [0.0 for _ in range(span)]
    denominator = [0.0 for _ in range(span)]

    for _, x_value, value in projected:
        for index in range(span):
            weight = gaussian_weight(index - x_value, sigma)
            denominator[index] += weight
            numerator[index] += heatmap_numerator_term(mode, weight, value)

    if mode == "mean":
        raw_values = [
            0.0 if count == 0 else total / count
            for total, count in zip(numerator, denominator)
        ]
    else:
        raw_values = numerator

    return normalize_signal(raw_values)


def normalize_matrix(matrix: Sequence[Sequence[float]]) -> List[List[float]]:
    """Scale a matrix to the range 0..1."""
    flattened = [value for row in matrix for value in row]
    if not flattened:
        return []
    high = max(flattened)
    if high <= 0:
        return [[0.0 for value in row] for row in matrix]
    return [[value / high for value in row] for row in matrix]


def build_mean_heatmap(
    numerator: Sequence[Sequence[float]],
    denominator: Sequence[Sequence[float]],
) -> List[List[float]]:
    """Return cell-wise averages from numerator and denominator grids."""
    raw_values = []
    for row_num, row_den in zip(numerator, denominator):
        raw_values.append(
            [
                0.0 if count == 0 else total / count
                for total, count in zip(row_num, row_den)
            ]
        )
    return raw_values


def compute_evolving_heatmap(  # noqa: CCR001
    projected: Sequence[Tuple[str, float, float]],
    *,
    row_positions: Dict[str, int],
    row_count: int,
    span: int,
    mode: str,
    sigma_x: float,
    sigma_y: float,
) -> List[List[float]]:
    """Compute a smoothed 2D heatmap that preserves change across rows."""
    if not projected:
        return [[0.0 for _ in range(span)] for _ in range(row_count)]
    if sigma_x <= 0 or sigma_y <= 0:
        raise ValueError("Heatmap sigmas must be positive")

    numerator = [[0.0 for _ in range(span)] for _ in range(row_count)]
    denominator = [[0.0 for _ in range(span)] for _ in range(row_count)]

    for row_key, x_value, value in projected:
        point_row = row_positions[row_key]
        for row_index in range(row_count):
            row_weight = gaussian_weight(row_index - point_row, sigma_y)
            for column_index in range(span):
                column_weight = gaussian_weight(
                    column_index - x_value, sigma_x
                )
                weight = row_weight * column_weight
                denominator[row_index][column_index] += weight
                numerator[row_index][column_index] += heatmap_numerator_term(
                    mode, weight, value
                )

    raw_values = (
        build_mean_heatmap(numerator, denominator)
        if mode == "mean"
        else numerator
    )

    return normalize_matrix(raw_values)


def render_heatmap(
    ax: plt.Axes,
    *,
    projected: Sequence[Tuple[str, float, float]],
    row_positions: Dict[str, int],
    row_count: int,
    span: int,
    style: str,
    mode: str,
    sigma_x: float,
    sigma_y: float,
    alpha: float,
) -> None:
    """Render either the collapsed or evolving seasonal heatmap."""
    if style == "seasonal":
        heat_values = compute_heatmap_signal(
            projected,
            span=span,
            mode=mode,
            sigma=sigma_x,
        )
        image = [heat_values, heat_values]
    elif style == "evolving":
        image = compute_evolving_heatmap(
            projected,
            row_positions=row_positions,
            row_count=row_count,
            span=span,
            mode=mode,
            sigma_x=sigma_x,
            sigma_y=sigma_y,
        )
    else:  # pragma: no cover - defensive branch
        raise ValueError(f"Unsupported heatmap style {style!r}")

    ax.imshow(
        image,
        cmap="YlOrRd",
        aspect="auto",
        interpolation="bilinear",
        alpha=alpha,
        extent=(-0.5, span - 0.5, -0.5, row_count - 0.5),
        origin="lower",
        zorder=0.1,
    )


def month_line_positions(use_leap_calendar: bool) -> List[int]:
    """Return day offsets for month-start guide lines."""
    reference_year = 2024 if use_leap_calendar else 2023
    positions: List[int] = []
    for month in range(2, 13):
        yday = dt.date(reference_year, month, 1).timetuple().tm_yday
        positions.append(yday - 1)
    return positions


def year_x_limit(dates: Iterable[dt.date]) -> int:
    """Return the x-axis extent for year plots."""
    years = sorted({date.year for date in dates})
    if not years:
        return 365
    if any(is_leap_year(year) for year in years):
        return 366
    return 365


def make_row_positions(
    projected: Sequence[Tuple[str, float, float]],
) -> Tuple[Dict[str, int], List[str]]:
    """Create top-down y positions for each plotted row."""
    row_labels = sorted({row_key for row_key, _, _ in projected}, reverse=True)
    return {label: idx for idx, label in enumerate(row_labels)}, row_labels


def configure_x_axis(
    ax: plt.Axes,
    period: str,
    x_limit: int,
    draw_month_lines: bool,
    use_leap_calendar: bool,
) -> None:
    """Configure x-axis ticks and optional guide lines."""
    if period == "year":
        month_starts = month_line_positions(use_leap_calendar)
        month_labels = [calendar.month_abbr[month] for month in range(1, 13)]
        ax.set_xlim(-1, x_limit)
        ax.set_xticks([0] + month_starts)
        ax.set_xticklabels(month_labels)
        ax.set_xlabel("Day of year")
        if draw_month_lines:
            for position in month_starts:
                ax.axvline(
                    position,
                    color="lightgray",
                    linewidth=0.8,
                    zorder=0,
                )
        return

    if period == "month":
        ax.set_xlim(-0.5, 30.5)
        ax.set_xticks([0, 6, 13, 20, 27, 30])
        ax.set_xticklabels(["1", "7", "14", "21", "28", "31"])
        ax.set_xlabel("Day of month")
        return

    ax.set_xlim(-0.5, 6.5)
    ax.set_xticks(range(7))
    ax.set_xticklabels(WEEKDAY_LABELS)
    ax.set_xlabel("Day of week")


def plot_density_marginals(
    top_ax: plt.Axes,
    side_ax: plt.Axes,
    readings: Sequence[Tuple[str, str, Sequence[PeriodPoint]]],
    row_positions: Dict[str, int],
    span: int,
    *,
    legend: bool = True,
) -> None:
    """Draw stacked reading counts per period position and per row."""
    column_totals = np.zeros(span)
    row_totals = np.zeros(len(row_positions))
    for label, colour, points in readings:
        columns = np.bincount(
            [int(point.x_value) for point in points], minlength=span
        )
        rows = np.bincount(
            [row_positions[point.row_key] for point in points],
            minlength=len(row_positions),
        )
        top_ax.bar(
            range(span),
            columns,
            bottom=column_totals,
            width=1.0,
            color=colour,
            linewidth=0,
            label=label,
        )
        side_ax.barh(
            range(len(row_positions)),
            rows,
            left=row_totals,
            height=0.8,
            color=colour,
            linewidth=0,
        )
        column_totals += columns
        row_totals += rows
    top_ax.set_ylabel("Readings")
    top_ax.yaxis.set_major_locator(MaxNLocator(nbins=3, integer=True))
    top_ax.tick_params(labelbottom=False)
    side_ax.set_xlabel("Readings")
    side_ax.xaxis.set_major_locator(MaxNLocator(nbins=3, integer=True))
    side_ax.tick_params(labelleft=False)
    if legend:
        top_ax.legend(fontsize="small", loc="upper left")


def plot_seasonal_series(  # noqa: CCR001
    series_list: Sequence[SeriesData],
    *,
    aggregate_series: SeriesData | None = None,
    period: str,
    title: str,
    color: str | None,
    min_size: float,
    max_size: float,
    alpha: float,
    heatmap: bool,
    heatmap_style: str,
    heatmap_mode: str,
    heatmap_sigma_x: float,
    heatmap_sigma_y: float,
    heatmap_alpha: float,
    show_month_lines: bool,
    density_series: Sequence[SeriesData] | None = None,
    sources_summed: bool = False,
) -> plt.Figure:
    """Plot repeated-period scatter points for one or more series.

    With *density_series*, marginal strips count those series' actual
    readings per period position (above) and per row (right).
    *sources_summed* says they were replaced by one summed series.
    """
    sns.set_theme(style="whitegrid")
    density = density_series is not None and bool(series_list)
    if density:
        fig = plt.figure(figsize=(11, 8))
        grid = fig.add_gridspec(
            2, 2, height_ratios=(1, 5), width_ratios=(8, 1)
        )
        ax = fig.add_subplot(grid[1, 0])
        top_ax = fig.add_subplot(grid[0, 0], sharex=ax)
        side_ax = fig.add_subplot(grid[1, 1], sharey=ax)
        top_ax.set_title(title)
    else:
        fig, ax = plt.subplots(figsize=(11, 7))
        ax.set_title(title)
    ax.set_ylabel("Year" if period == "year" else period.capitalize())

    if not series_list:
        configure_x_axis(
            ax,
            period,
            x_limit=365,
            draw_month_lines=False,
            use_leap_calendar=False,
        )
        fig.tight_layout()
        return fig

    projected_by_series = [
        (series.label, project_series_to_period(series, period))
        for series in series_list
    ]
    coverage_by_series = [
        (series.label, project_usage_coverage_to_period(series, period))
        for series in series_list
    ]
    aggregate_projected = (
        project_series_to_period(aggregate_series, period)
        if aggregate_series is not None
        else []
    )
    all_projected = [
        point for _, projected in projected_by_series for point in projected
    ] + aggregate_projected
    source_coverage = [
        point for _, projected in coverage_by_series for point in projected
    ]
    heatmap_coverage = (
        aggregate_projected
        if aggregate_series is not None
        else source_coverage
    )
    default_colors = plt.rcParams["axes.prop_cycle"].by_key()["color"]
    density_sources = list(density_series) if density else []
    # The summed series is drawn in the first colour, so its sources take
    # the colours after it.
    colour_offset = 1 if sources_summed else 0
    density_dates = []
    density_readings = []
    for index, series in enumerate(density_sources):
        dates = reading_dates(series)
        density_dates.append(dates)
        density_readings.append(
            (
                series.label,
                (
                    color
                    if color is not None
                    else default_colors[
                        (index + colour_offset) % len(default_colors)
                    ]
                ),
                [period_point(date, period) for date in dates],
            )
        )
    # A final cumulative reading closes its interval, so its row may hold
    # no coverage; it still needs a row for its count.
    reading_rows = [
        (point.row_key, point.x_value, 0.0)
        for _, _, points in density_readings
        for point in points
    ]
    row_positions, row_labels = make_row_positions(
        all_projected + source_coverage + reading_rows
    )

    all_values = [value for _, _, value in all_projected]
    size_lookup = size_map(all_values, min_size, max_size)
    size_by_index = dict(enumerate(size_lookup))

    all_dates = [
        date
        for series in series_list
        for date, _ in (
            series.raw_points if series.diff_enabled else series.points
        )
    ] + [date for dates in density_dates for date in dates]
    use_leap_calendar = False
    if period == "year":
        years = sorted({date.year for date in all_dates})
        use_leap_calendar = bool(years) and all(
            is_leap_year(year) for year in years
        )
    x_span = period_span(
        period,
        year_length=year_x_limit(all_dates),
    )

    if heatmap and row_labels:
        render_heatmap(
            ax,
            projected=heatmap_coverage,
            row_positions=row_positions,
            row_count=len(row_labels),
            span=x_span,
            style=heatmap_style,
            mode=heatmap_mode,
            sigma_x=heatmap_sigma_x,
            sigma_y=heatmap_sigma_y,
            alpha=heatmap_alpha,
        )

    offset = 0
    for series_index, (label, projected) in enumerate(projected_by_series):
        x_values = [x_value for _, x_value, _ in projected]
        y_values = [row_positions[row_key] for row_key, _, _ in projected]
        sizes = [
            size_by_index[offset + point_index]
            for point_index in range(len(projected))
        ]
        offset += len(projected)
        scatter_color = (
            color
            if color is not None
            else default_colors[series_index % len(default_colors)]
        )
        series = series_list[series_index]
        if series.diff_enabled:
            for row_key, start_x, end_x in project_usage_segments(
                series, period
            ):
                ax.hlines(
                    row_positions[row_key],
                    start_x,
                    end_x,
                    color=scatter_color,
                    alpha=min(alpha, 0.25),
                    linewidth=3,
                    zorder=1,
                )
        ax.scatter(
            x_values,
            y_values,
            s=sizes,
            color=scatter_color,
            alpha=alpha,
            edgecolors="none",
            label=label,
        )

    if aggregate_series is not None:
        x_values = [x_value for _, x_value, _ in aggregate_projected]
        y_values = [
            row_positions[row_key] for row_key, _, _ in aggregate_projected
        ]
        sizes = [
            size_by_index[offset + point_index]
            for point_index in range(len(aggregate_projected))
        ]
        aggregate_color = color if color is not None else "black"
        ax.scatter(
            x_values,
            y_values,
            s=sizes,
            facecolors="none",
            edgecolors=aggregate_color,
            marker="s",
            linewidths=0.8,
            alpha=alpha,
            zorder=3,
            label=aggregate_series.label,
        )

    ax.set_yticks(range(len(row_labels)))
    ax.set_yticklabels(row_labels)
    ax.invert_yaxis()

    configure_x_axis(
        ax,
        period,
        x_limit=x_span,
        draw_month_lines=show_month_lines and period == "year",
        use_leap_calendar=use_leap_calendar,
    )

    if density:
        plot_density_marginals(
            top_ax,
            side_ax,
            density_readings,
            row_positions,
            x_span,
            legend=color is None
            and (sources_summed or len(density_readings) > 1),
        )

    if len(series_list) > 1 or aggregate_series is not None:
        ax.legend()

    fig.tight_layout()
    return fig


def create_parser() -> argparse.ArgumentParser:
    """Create the seasonal plot argument parser."""

    class HelpFormatter(
        argparse.ArgumentDefaultsHelpFormatter,
        argparse.RawDescriptionHelpFormatter,
    ):
        """Formatter combining defaults with wrapped overview text."""

    parser = argparse.ArgumentParser(
        description=HELP_OVERVIEW,
        formatter_class=HelpFormatter,
    )
    input_group = parser.add_argument_group("input and grouping")
    point_group = parser.add_argument_group("point appearance")
    heatmap_group = parser.add_argument_group("heatmap overlay")
    guide_group = parser.add_argument_group("reference guides")
    output_group = parser.add_argument_group("output")
    diagnostics_group = parser.add_argument_group("diagnostics")

    input_group.add_argument(
        "files",
        nargs="+",
        metavar="FILE[:LABEL]",
        help=(
            "Input file names. " + SERIES_DIR_HELP + " "
            "Append :LABEL to customise the legend entry."
        ),
    )
    input_group.add_argument(
        "--sum",
        action="store_true",
        help=(
            "Sum direct values sharing a date. For cumulative inputs, sum "
            "inferred daily rates only where every series has non-reset "
            "coverage, while retaining source intervals and observations."
        ),
    )
    diff_group = input_group.add_mutually_exclusive_group()
    diff_group.add_argument(
        "--diff",
        dest="diff",
        action="store_true",
        default=argparse.SUPPRESS,
        help=(
            "Interpret every input as cumulative readings and display "
            "inferred usage. This changes data semantics, not plot style."
        ),
    )
    diff_group.add_argument(
        "--no-diff",
        dest="diff",
        action="store_false",
        default=argparse.SUPPRESS,
        help=(
            "Interpret every input as direct values, ignoring diff_type. "
            "This changes data semantics, not plot style."
        ),
    )
    input_group.add_argument(
        "--period",
        default="year",
        help=(
            "Repeated period to plot. Prefixes of year, month and week "
            "are accepted."
        ),
    )
    point_group.add_argument(
        "--color",
        help="Matplotlib-compatible point colour to use for all series.",
    )
    point_group.add_argument(
        "--min-size",
        type=float,
        default=None,
        help=(
            "Minimum point diameter in points. If only one of min-size or "
            "max-size is given and it crosses the default opposite bound, "
            "the unset bound is pulled to match."
        ),
    )
    point_group.add_argument(
        "--max-size",
        type=float,
        default=None,
        help=(
            "Maximum point diameter in points. If only one of min-size or "
            "max-size is given and it crosses the default opposite bound, "
            "the unset bound is pulled to match."
        ),
    )
    point_group.add_argument(
        "--alpha",
        type=float,
        default=0.75,
        help="Point opacity between 0 and 1.",
    )
    heatmap_group.add_argument(
        "--heatmap",
        action="store_true",
        help="Overlay a smoothed seasonal heatmap behind the points.",
    )
    heatmap_group.add_argument(
        "--heatmap-style",
        default="seasonal",
        help=(
            "Heatmap layout. Prefixes of seasonal and evolving are "
            "accepted. Seasonal collapses all rows into one shared signal; "
            "evolving preserves row-to-row drift."
        ),
    )
    heatmap_group.add_argument(
        "--heatmap-mode",
        default="sum",
        help=(
            "Heatmap weighting. Prefixes of sum, mean and count are "
            "accepted. Sum highlights recurring total magnitude, mean "
            "highlights recurring average intensity, and count highlights "
            "recurring frequency."
        ),
    )
    heatmap_group.add_argument(
        "--heatmap-sigma",
        type=float,
        help=(
            "Horizontal heatmap smoothing width in period units. When "
            "omitted, the default depends on the period: year=10, "
            "month=2, week=0.75."
        ),
    )
    heatmap_group.add_argument(
        "--heatmap-sigma-y",
        type=float,
        default=DEFAULT_HEATMAP_SIGMA_Y,
        help=(
            "Vertical smoothing in row units for evolving heatmaps. Larger "
            "values blend more strongly across nearby rows."
        ),
    )
    heatmap_group.add_argument(
        "--heatmap-alpha",
        type=float,
        default=DEFAULT_HEATMAP_ALPHA,
        help="Heatmap opacity between 0 and 1.",
    )
    density_group = point_group.add_mutually_exclusive_group()
    density_group.add_argument(
        "--density",
        action="store_true",
        default=argparse.SUPPRESS,
        help=(
            "Add marginal strips counting each source series' actual "
            "readings per position in the period (above) and per row "
            "(right). Counts use the readings before summation. "
            "Overrides sidecar density settings."
        ),
    )
    density_group.add_argument(
        "--no-density",
        dest="density",
        action="store_false",
        default=argparse.SUPPRESS,
        help="Omit the marginal strips, overriding sidecar settings.",
    )
    guide_group.add_argument(
        "--no-month-lines",
        action="store_true",
        help="Disable the default month-boundary guide lines in year view.",
    )
    point_group.add_argument(
        "-t",
        "--title",
        help="Title for the plot. Defaults to the space-separated filenames.",
    )
    add_output_argument(output_group)
    diagnostics_group.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Print additional information about the loaded and plotted data.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:  # noqa: CCR001
    """Entry point for the ``tsd-season-plot`` command."""
    parser = create_parser()
    args = parser.parse_args(argv)
    prepare_output(parser, args.output)

    def log(message: str) -> None:
        if args.verbose:
            print(message)

    try:
        period = resolve_prefix(args.period, PERIODS)
    except PrefixMatchError as exc:
        parser.error(str(exc))
    try:
        heatmap_style = resolve_prefix(args.heatmap_style, HEATMAP_STYLES)
    except PrefixMatchError as exc:
        parser.error(str(exc))
    try:
        heatmap_mode = resolve_prefix(args.heatmap_mode, HEATMAP_MODES)
    except PrefixMatchError as exc:
        parser.error(str(exc))

    min_size, max_size = resolve_size_bounds(args.min_size, args.max_size)
    heatmap_sigma_x = resolve_heatmap_sigma(period, args.heatmap_sigma)
    if min_size <= 0 or max_size <= 0:
        parser.error("Point sizes must be positive")
    if min_size > max_size:
        parser.error("--min-size cannot exceed --max-size")
    if not 0 < args.alpha <= 1:
        parser.error("--alpha must be between 0 and 1")
    if heatmap_sigma_x <= 0:
        parser.error("--heatmap-sigma must be positive")
    if args.heatmap_sigma_y <= 0:
        parser.error("--heatmap-sigma-y must be positive")
    if not 0 < args.heatmap_alpha <= 1:
        parser.error("--heatmap-alpha must be between 0 and 1")

    file_specs = [parse_filespec(value) for value in args.files]
    filenames = [name for name, _ in file_specs]
    base_dir = resolve_tsd_dir()
    log(f"Reading data from base directory: {base_dir}")
    log(f"Period resolved to: {period}")
    try:
        warn_about_sidecars(parser, filenames, base_dir)
        (density,) = resolve_sidecar_options(
            filenames,
            base_dir,
            args,
            (SidecarOption("density", parse_config_bool, False),),
        )
    except ValueError as exc:
        parser.error(str(exc))
    log(f"Density strips: {'on' if density else 'off'}")
    if args.heatmap:
        log(
            "Heatmap enabled with {} style, {} mode, sigma-x {}, "
            "sigma-y {}.".format(
                heatmap_style,
                heatmap_mode,
                heatmap_sigma_x,
                args.heatmap_sigma_y,
            )
        )

    try:
        diff_override = getattr(args, "diff", None)
        series = [
            load_plot_series(filename, label, base_dir, diff_override)
            for filename, label in file_specs
        ]
    except ValueError as exc:
        parser.error(str(exc))
    insufficient_usage = [
        item.filename
        for item in series
        if item.diff_enabled and len(item.raw_points) < 2
    ]
    if insufficient_usage:
        parser.error(
            "cumulative series need at least two readings to infer usage: "
            + ", ".join(insufficient_usage)
        )
    total_points = sum(len(item.points) for item in series)
    log(
        "Loaded {} series containing {} points in total.".format(
            len(series), total_points
        )
    )
    for item in series:
        log(
            "  {}: differencing {} ({})".format(
                item.label,
                "enabled" if item.diff_enabled else "disabled",
                item.diff_source,
            )
        )

    source_series = series
    aggregate_series: SeriesData | None = None
    if args.sum:
        any_cumulative = any(item.diff_enabled for item in series)
        all_cumulative = all(item.diff_enabled for item in series)
        if any_cumulative and not all_cumulative:
            parser.error(
                "--sum cannot mix cumulative usage rates with direct values"
            )
        if all_cumulative:
            aggregation = aggregate_cumulative_usage(series)
            if not aggregation.series.points:
                parser.error(
                    "--sum found no dates with non-reset usage coverage "
                    "from every cumulative input"
                )
            aggregate_series = aggregation.series
            log(
                "Summing inferred daily usage on strict shared coverage: "
                "{} included, {} excluded candidate days ({} touched by "
                "reset intervals).".format(
                    aggregation.shared_days,
                    aggregation.excluded_days,
                    aggregation.reset_days,
                )
            )
        else:
            log("Summing direct values across files by date.")
            series = [sum_series(series)]
            log(
                f"Summed series has {len(series[0].points)} aggregated points."
            )

    if total_points:
        values = [value for item in series for _, value in item.points]
        dates = [date for item in series for date, _ in item.points]
        log(f"Date range: {min(dates)} – {max(dates)}")
        log(f"Value range: {min(values)} – {max(values)}")
    else:
        log("No data points found in the provided files.")
    if aggregate_series is not None:
        aggregate_dates = [date for date, _ in aggregate_series.points]
        aggregate_values = [value for _, value in aggregate_series.points]
        log(
            f"Aggregate date range: {min(aggregate_dates)} – "
            f"{max(aggregate_dates)}"
        )
        log(
            f"Aggregate value range: {min(aggregate_values)} – "
            f"{max(aggregate_values)}"
        )

    if density:
        for item in source_series:
            log(f"  density {item.label}: {len(item.raw_points)} readings")

    title = format_title(args, filenames)
    log(f"Plot title: {title}")

    figure = plot_seasonal_series(
        series,
        aggregate_series=aggregate_series,
        period=period,
        title=title,
        color=args.color,
        min_size=min_size,
        max_size=max_size,
        alpha=args.alpha,
        heatmap=args.heatmap,
        heatmap_style=heatmap_style,
        heatmap_mode=heatmap_mode,
        heatmap_sigma_x=heatmap_sigma_x,
        heatmap_sigma_y=args.heatmap_sigma_y,
        heatmap_alpha=args.heatmap_alpha,
        show_month_lines=not args.no_month_lines,
        density_series=source_series if density else None,
        sources_summed=args.sum and aggregate_series is None,
    )
    log(f"Generated figure with {len(figure.axes)} axes.")
    show_or_save(parser, figure, args.output, log)
