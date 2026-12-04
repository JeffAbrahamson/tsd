"""Tests for the :mod:`tsd_plot.seasonal` module."""

import datetime as dt

import matplotlib
import matplotlib.pyplot as plt
import pytest
from matplotlib.collections import PathCollection

matplotlib.use("Agg")

from tsd import cli as tsd_cli
from tsd_plot import seasonal


@pytest.fixture(autouse=True)
def _no_show(monkeypatch):
    """Prevent matplotlib from opening GUI windows during tests."""
    monkeypatch.setattr(plt, "show", lambda: None)
    yield
    plt.close("all")


@pytest.fixture(autouse=True)
def _isolate_config(tmp_path, monkeypatch):
    """Keep the developer's tsd config and TSD_DIR out of the tests."""

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "no-config"))
    monkeypatch.delenv("TSD_DIR", raising=False)
    monkeypatch.setattr(tsd_cli, "G_CONFIG", {})


def test_project_series_to_year_period():
    """Year projection should preserve day-of-year positions."""
    series = seasonal.SeriesData(
        label="demo",
        filename="demo",
        points=[
            (dt.date(2024, 1, 1), 1.0),
            (dt.date(2024, 12, 31), 2.0),
        ],
    )

    projected = seasonal.project_series_to_period(series, "year")

    assert projected == [("2024", 0.0, 1.0), ("2024", 365.0, 2.0)]


def test_usage_intervals_use_midpoints_and_show_coverage(tmp_path):
    """Seasonal usage should mark its midpoint and retain interval extent."""
    (tmp_path / "water").write_text(
        "2024-01-01 10\n2024-01-05 18\n", encoding="utf8"
    )
    series = seasonal.load_plot_series("water", "water", tmp_path, True)

    markers = seasonal.project_series_to_period(series, "year")
    coverage = seasonal.project_usage_coverage_to_period(series, "year")
    segments = seasonal.project_usage_segments(series, "year")

    assert markers == [("2024", 2.0, 2.0)]
    assert coverage == [
        ("2024", 0.0, 2.0),
        ("2024", 1.0, 2.0),
        ("2024", 2.0, 2.0),
        ("2024", 3.0, 2.0),
    ]
    assert segments == [("2024", -0.5, 3.5)]


def test_cumulative_sum_uses_only_strict_shared_coverage(tmp_path):
    """Different reading schedules should sum only their supported overlap."""
    (tmp_path / "water").write_text(
        "2024-01-01 10\n2024-01-05 18\n", encoding="utf8"
    )
    (tmp_path / "electric").write_text(
        "2024-01-03 20\n2024-01-07 32\n", encoding="utf8"
    )
    series = [
        seasonal.load_plot_series("water", "water", tmp_path, True),
        seasonal.load_plot_series("electric", "electric", tmp_path, True),
    ]

    aggregation = seasonal.aggregate_cumulative_usage(series)

    assert aggregation.series.points == [
        (dt.date(2024, 1, 3), 5.0),
        (dt.date(2024, 1, 4), 5.0),
    ]
    assert aggregation.candidate_days == 6
    assert aggregation.shared_days == 2
    assert aggregation.excluded_days == 4
    assert aggregation.reset_days == 0


def test_cumulative_sum_treats_reset_coverage_as_missing(tmp_path):
    """A reset should remove its dates instead of contributing zero usage."""
    (tmp_path / "water").write_text(
        "2024-01-01 10\n2024-01-03 14\n2024-01-05 1\n" "2024-01-07 7\n",
        encoding="utf8",
    )
    (tmp_path / "electric").write_text(
        "2024-01-01 20\n2024-01-07 26\n", encoding="utf8"
    )
    series = [
        seasonal.load_plot_series("water", "water", tmp_path, True),
        seasonal.load_plot_series("electric", "electric", tmp_path, True),
    ]

    aggregation = seasonal.aggregate_cumulative_usage(series)

    assert aggregation.series.points == [
        (dt.date(2024, 1, 1), 3.0),
        (dt.date(2024, 1, 2), 3.0),
        (dt.date(2024, 1, 5), 4.0),
        (dt.date(2024, 1, 6), 4.0),
    ]
    assert aggregation.excluded_days == 2
    assert aggregation.reset_days == 2


def test_size_map_uses_diameter_bounds():
    """Point sizes should respect the requested diameter bounds."""
    sizes = seasonal.size_map([1.0, 3.0, 5.0], 4.0, 10.0)

    assert sizes[0] == pytest.approx(16.0)
    assert sizes[-1] == pytest.approx(100.0)


def test_resolve_size_bounds_promotes_single_override():
    """Single-sided size overrides should expand the opposite bound."""
    assert seasonal.resolve_size_bounds(20.0, None) == (20.0, 20.0)
    assert seasonal.resolve_size_bounds(None, 4.0) == (4.0, 4.0)
    assert seasonal.resolve_size_bounds(7.0, None) == (7.0, 16.0)
    assert seasonal.resolve_size_bounds(None, 12.0) == (5.0, 12.0)


def test_compute_heatmap_signal_finds_recurring_peak():
    """Heatmap smoothing should highlight repeated seasonal positions."""
    projected = [
        ("2024", 10.0, 4.0),
        ("2025", 10.0, 5.0),
        ("2024", 25.0, 1.0),
    ]

    signal = seasonal.compute_heatmap_signal(
        projected,
        span=31,
        mode="sum",
        sigma=1.5,
    )

    assert signal[10] == pytest.approx(1.0)
    assert signal[10] > signal[25]


def test_compute_heatmap_signal_mean_mode_uses_average_value():
    """Mean mode should not let frequent low values dominate a hot zone."""
    projected = [
        ("2024", 3.0, 2.0),
        ("2025", 3.0, 2.0),
        ("2024", 5.0, 9.0),
    ]

    signal = seasonal.compute_heatmap_signal(
        projected,
        span=7,
        mode="mean",
        sigma=0.5,
    )

    assert signal[5] > signal[3]


def test_compute_evolving_heatmap_preserves_row_shift():
    """Evolving heatmaps should retain a gradual seasonal shift."""
    projected = [
        ("2025", 8.0, 3.0),
        ("2024", 10.0, 3.0),
        ("2023", 12.0, 3.0),
    ]
    row_positions = {"2025": 0, "2024": 1, "2023": 2}

    image = seasonal.compute_evolving_heatmap(
        projected,
        row_positions=row_positions,
        row_count=3,
        span=20,
        mode="sum",
        sigma_x=0.8,
        sigma_y=0.35,
    )

    peaks = [row.index(max(row)) for row in image]
    assert peaks == [8, 10, 12]


def test_plot_seasonal_series_adds_month_lines_for_year_view():
    """Year plots should include the default month-boundary guides."""
    series = [
        seasonal.SeriesData(
            label="demo",
            filename="demo",
            points=[
                (dt.date(2023, 1, 1), 1.0),
                (dt.date(2024, 2, 29), 3.0),
            ],
        )
    ]

    figure = seasonal.plot_seasonal_series(
        series,
        period="year",
        title="Seasonal",
        color="tab:blue",
        min_size=4.0,
        max_size=8.0,
        alpha=0.75,
        heatmap=True,
        heatmap_style="seasonal",
        heatmap_mode="sum",
        heatmap_sigma_x=10.0,
        heatmap_sigma_y=0.75,
        heatmap_alpha=0.35,
        show_month_lines=True,
    )

    axis = figure.axes[0]
    assert axis.get_yticklabels()[0].get_text() == "2024"
    assert len(axis.collections) == 1
    assert len(axis.images) == 1
    assert len(axis.lines) == 11


def test_cumulative_sum_plot_retains_sources_and_marks_estimate(tmp_path):
    """The inferred aggregate should not replace observed source intervals."""
    (tmp_path / "water").write_text(
        "2024-01-01 10\n2024-01-05 18\n", encoding="utf8"
    )
    (tmp_path / "electric").write_text(
        "2024-01-01 20\n2024-01-05 24\n", encoding="utf8"
    )
    series = [
        seasonal.load_plot_series("water", "water", tmp_path, True),
        seasonal.load_plot_series("electric", "electric", tmp_path, True),
    ]
    aggregate = seasonal.aggregate_cumulative_usage(series).series

    figure = seasonal.plot_seasonal_series(
        series,
        aggregate_series=aggregate,
        period="year",
        title="Combined usage",
        color=None,
        min_size=4.0,
        max_size=8.0,
        alpha=0.75,
        heatmap=False,
        heatmap_style="seasonal",
        heatmap_mode="sum",
        heatmap_sigma_x=10.0,
        heatmap_sigma_y=0.75,
        heatmap_alpha=0.35,
        show_month_lines=False,
    )

    axis = figure.axes[0]
    _, labels = axis.get_legend_handles_labels()
    point_layers = [
        collection
        for collection in axis.collections
        if isinstance(collection, PathCollection)
    ]
    assert len(point_layers) == 3
    assert labels == ["water", "electric", "sum (inferred daily)"]


def test_cumulative_sum_keeps_source_rows_outside_shared_coverage(tmp_path):
    """Source segments may cross a period boundary before shared coverage."""
    (tmp_path / "water").write_text(
        "2024-12-25 0\n2025-01-10 16\n", encoding="utf8"
    )
    (tmp_path / "electric").write_text(
        "2025-01-01 0\n2025-01-10 18\n", encoding="utf8"
    )
    series = [
        seasonal.load_plot_series("water", "water", tmp_path, True),
        seasonal.load_plot_series("electric", "electric", tmp_path, True),
    ]
    aggregate = seasonal.aggregate_cumulative_usage(series).series

    figure = seasonal.plot_seasonal_series(
        series,
        aggregate_series=aggregate,
        period="year",
        title="Cross-year usage",
        color=None,
        min_size=4.0,
        max_size=8.0,
        alpha=0.75,
        heatmap=True,
        heatmap_style="seasonal",
        heatmap_mode="sum",
        heatmap_sigma_x=10.0,
        heatmap_sigma_y=0.75,
        heatmap_alpha=0.35,
        show_month_lines=False,
    )

    row_labels = [
        label.get_text() for label in figure.axes[0].get_yticklabels()
    ]
    assert row_labels == ["2025", "2024"]


def test_cumulative_sum_heatmap_uses_only_aggregate(tmp_path, monkeypatch):
    """Aggregate heatmaps must not double-count the retained source layers."""
    (tmp_path / "water").write_text(
        "2024-01-01 10\n2024-01-03 14\n", encoding="utf8"
    )
    series = [seasonal.load_plot_series("water", "water", tmp_path, True)]
    aggregate = seasonal.aggregate_cumulative_usage(series).series
    rendered = {}

    def capture_heatmap(_ax, **kwargs):
        rendered.update(kwargs)

    monkeypatch.setattr(seasonal, "render_heatmap", capture_heatmap)

    seasonal.plot_seasonal_series(
        series,
        aggregate_series=aggregate,
        period="year",
        title="Combined usage",
        color=None,
        min_size=4.0,
        max_size=8.0,
        alpha=0.75,
        heatmap=True,
        heatmap_style="seasonal",
        heatmap_mode="count",
        heatmap_sigma_x=10.0,
        heatmap_sigma_y=0.75,
        heatmap_alpha=0.35,
        show_month_lines=False,
    )

    assert rendered["projected"] == [
        ("2024", 0.0, 2.0),
        ("2024", 1.0, 2.0),
    ]


def test_main_reads_files_and_respects_no_month_lines(
    tmp_path, monkeypatch, capsys
):
    """CLI should load data and emit useful verbose information."""
    data_dir = tmp_path / "tsd"
    data_dir.mkdir()
    (data_dir / "rain").write_text(
        "\n".join(
            [
                "2024-01-01\t1",
                "2024-02-29\t3",
                "2025-01-10\t2",
            ]
        ),
        encoding="utf8",
    )

    monkeypatch.setenv("TSD_DIR", str(data_dir))

    seasonal.main(
        [
            "rain",
            "--period",
            "ye",
            "--color",
            "black",
            "--min-size",
            "6",
            "--max-size",
            "12",
            "--alpha",
            "0.6",
            "--heatmap",
            "--heatmap-style",
            "evo",
            "--heatmap-mode",
            "co",
            "--heatmap-sigma",
            "1.2",
            "--heatmap-sigma-y",
            "0.5",
            "--heatmap-alpha",
            "0.4",
            "--no-month-lines",
            "--verbose",
        ]
    )

    captured = capsys.readouterr()
    assert "Period resolved to: year" in captured.out
    assert (
        "Heatmap enabled with evolving style, count mode, sigma-x 1.2, "
        "sigma-y 0.5." in captured.out
    )
    assert "Loaded 1 series containing 3 points in total." in captured.out
    assert "Value range: 1.0 – 3.0" in captured.out


def test_main_reads_from_tsd_dir_environment_variable(
    tmp_path, monkeypatch, capsys
):
    """CLI should read series from $TSD_DIR."""
    data_dir = tmp_path / "custom-tsd"
    data_dir.mkdir()
    (data_dir / "rain").write_text("2024-01-01\t1\n", encoding="utf8")

    monkeypatch.setenv("TSD_DIR", str(data_dir))

    seasonal.main(["rain", "--verbose"])

    captured = capsys.readouterr()
    assert f"Reading data from base directory: {data_dir}" in captured.out


def test_main_honors_diff_type_config(tmp_path, monkeypatch, capsys):
    """The seasonal CLI should derive midpoint usage from sidecar config."""
    (tmp_path / "water").write_text(
        "2024-01-01 10\n2024-01-05 18\n", encoding="utf8"
    )
    (tmp_path / "water.cfg").write_text("diff_type=1\n", encoding="utf8")
    monkeypatch.setenv("TSD_DIR", str(tmp_path))

    seasonal.main(["water", "--verbose"])

    output = capsys.readouterr().out
    assert "water: differencing enabled (water.cfg)" in output
    assert "2024-01-03" in output


def test_main_accepts_only_min_size(tmp_path, monkeypatch):
    """CLI should accept a lone minimum size above the default maximum."""
    data_dir = tmp_path / "tsd"
    data_dir.mkdir()
    (data_dir / "rain").write_text("2024-01-01\t1\n", encoding="utf8")

    monkeypatch.setenv("TSD_DIR", str(data_dir))

    seasonal.main(["rain", "--min-size", "20"])


def test_help_mentions_overview_groups_and_defaults(capsys):
    """Help output should summarize intent, groups, and default values."""
    with pytest.raises(SystemExit):
        seasonal.main(["--help"])

    captured = capsys.readouterr()
    assert "Plot repeated-season views of TSD time series" in captured.out
    assert "input and grouping:" in captured.out
    assert "point appearance:" in captured.out
    assert "heatmap overlay:" in captured.out
    assert "reference guides:" in captured.out
    assert "output:" in captured.out
    assert "diagnostics:" in captured.out
    assert "(default: year)" in captured.out
    assert "(default: 0.75)" in captured.out
    assert "--heatmap-style HEATMAP_STYLE" in captured.out
    assert "seasonal)" in captured.out
    assert "--diff" in captured.out
    assert "--no-diff" in captured.out
    assert "has no `--view`" in captured.out
    assert "This changes" in captured.out
    assert "not plot style" in captured.out


def test_seasonal_sum_reports_shared_coverage(tmp_path, monkeypatch, capsys):
    """The CLI should explain the strict daily cumulative sum policy."""
    (tmp_path / "water").write_text(
        "2024-01-01 10\n2024-01-05 18\n", encoding="utf8"
    )
    (tmp_path / "electric").write_text(
        "2024-01-01 20\n2024-01-05 28\n", encoding="utf8"
    )
    monkeypatch.setenv("TSD_DIR", str(tmp_path))

    seasonal.main(["water", "electric", "--diff", "--sum", "--verbose"])

    output = capsys.readouterr().out
    assert "strict shared coverage: 4 included, 0 excluded" in output
    assert "0 touched by reset intervals" in output
    assert "Aggregate date range: 2024-01-01 – 2024-01-04" in output
    assert "Aggregate value range: 4.0 – 4.0" in output


def test_seasonal_direct_sum_preserves_union_of_dates(tmp_path, monkeypatch):
    """Direct sums should retain dates that occur in only one input."""
    (tmp_path / "rain").write_text(
        "2024-01-01 1\n2024-01-02 2\n", encoding="utf8"
    )
    (tmp_path / "snow").write_text(
        "2024-01-02 3\n2024-01-03 4\n", encoding="utf8"
    )
    monkeypatch.setenv("TSD_DIR", str(tmp_path))
    plotted = {}

    def capture_plot(series_list, **kwargs):
        plotted["series"] = series_list
        plotted["aggregate"] = kwargs["aggregate_series"]
        return plt.figure()

    monkeypatch.setattr(seasonal, "plot_seasonal_series", capture_plot)

    seasonal.main(["rain", "snow", "--no-diff", "--sum"])

    assert plotted["aggregate"] is None
    assert plotted["series"][0].points == [
        (dt.date(2024, 1, 1), 1.0),
        (dt.date(2024, 1, 2), 5.0),
        (dt.date(2024, 1, 3), 4.0),
    ]


def test_seasonal_sum_rejects_absent_shared_coverage(
    tmp_path, monkeypatch, capsys
):
    """A cumulative sum without any common supported date is undefined."""
    (tmp_path / "water").write_text(
        "2024-01-01 10\n2024-01-03 14\n", encoding="utf8"
    )
    (tmp_path / "electric").write_text(
        "2024-01-05 20\n2024-01-07 24\n", encoding="utf8"
    )
    monkeypatch.setenv("TSD_DIR", str(tmp_path))

    with pytest.raises(SystemExit):
        seasonal.main(["water", "electric", "--diff", "--sum"])

    assert "no dates with non-reset usage coverage" in capsys.readouterr().err


def test_month_and_week_axes_skip_month_lines():
    """Non-year periods should not add month-boundary guide lines."""
    series = [
        seasonal.SeriesData(
            label="demo",
            filename="demo",
            points=[
                (dt.date(2024, 3, 1), 1.0),
                (dt.date(2024, 3, 2), 2.0),
            ],
        )
    ]

    month_figure = seasonal.plot_seasonal_series(
        series,
        period="month",
        title="By month",
        color=None,
        min_size=5.0,
        max_size=10.0,
        alpha=0.75,
        heatmap=False,
        heatmap_style="seasonal",
        heatmap_mode="sum",
        heatmap_sigma_x=2.0,
        heatmap_sigma_y=0.75,
        heatmap_alpha=0.35,
        show_month_lines=True,
    )
    week_figure = seasonal.plot_seasonal_series(
        series,
        period="week",
        title="By week",
        color=None,
        min_size=5.0,
        max_size=10.0,
        alpha=0.75,
        heatmap=False,
        heatmap_style="seasonal",
        heatmap_mode="sum",
        heatmap_sigma_x=0.75,
        heatmap_sigma_y=0.75,
        heatmap_alpha=0.35,
        show_month_lines=True,
    )

    assert len(month_figure.axes[0].lines) == 0
    assert len(week_figure.axes[0].lines) == 0


def test_output_saves_file_instead_of_showing(tmp_path, monkeypatch):
    def fail_show():
        raise AssertionError("plt.show() called with --output")

    (tmp_path / "mass").write_text("2024-01-01 60\n2024-02-01 70\n")
    monkeypatch.setenv("TSD_DIR", str(tmp_path))
    monkeypatch.setattr(plt, "show", fail_show)
    output = tmp_path / "season.pdf"
    figures_before = plt.get_fignums()

    seasonal.main(["mass", "--output", str(output)])

    assert output.read_bytes().startswith(b"%PDF")
    assert plt.get_fignums() == figures_before


def test_output_rejects_unknown_format(tmp_path, monkeypatch, capsys):
    (tmp_path / "mass").write_text("2024-01-01 60\n")
    monkeypatch.setenv("TSD_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as raised:
        seasonal.main(["mass", "-o", str(tmp_path / "x.xyz")])
    assert raised.value.code == 2
    assert "--output needs a file extension" in capsys.readouterr().err


def test_density_marginals_count_readings_by_position_and_row(
    tmp_path, monkeypatch, capsys
):
    (tmp_path / "meter").write_text(
        "2023-12-30 0\n2023-12-31 2\n2024-01-01 5\n", encoding="utf8"
    )
    (tmp_path / "meter.cfg").write_text("diff_type=1\n", encoding="utf8")
    monkeypatch.setenv("TSD_DIR", str(tmp_path))

    seasonal.main(["meter", "--density", "-v"])

    main_axis, top_axis, side_axis = plt.gcf().axes
    column_counts = {
        round(patch.get_x() + patch.get_width() / 2): patch.get_height()
        for patch in top_axis.patches
        if patch.get_height()
    }
    assert column_counts == {0: 1, 363: 1, 364: 1}
    # The final reading closes its interval; its year still gets a row.
    assert [tick.get_text() for tick in main_axis.get_yticklabels()] == [
        "2024",
        "2023",
    ]
    assert [patch.get_width() for patch in side_axis.patches] == [1, 2]
    assert top_axis.get_title() == "meter"
    assert "density meter: 3 readings" in capsys.readouterr().out


def test_density_marginals_stack_summed_sources(tmp_path, monkeypatch):
    (tmp_path / "a").write_text("2024-01-01 1\n2024-01-02 2\n")
    (tmp_path / "b").write_text("2024-01-02 3\n")
    monkeypatch.setenv("TSD_DIR", str(tmp_path))

    seasonal.main(["a", "b", "--sum", "--density", "--period", "week"])

    _, top_axis, _ = plt.gcf().axes
    _, labels = top_axis.get_legend_handles_labels()
    assert labels == ["a", "b"]
    heights = [patch.get_height() for patch in top_axis.patches]
    assert sum(heights) == 3


def test_density_marginals_skip_the_direct_sum_colour(tmp_path, monkeypatch):
    (tmp_path / "a").write_text("2024-01-01 1\n")
    (tmp_path / "b").write_text("2024-01-02 3\n")
    monkeypatch.setenv("TSD_DIR", str(tmp_path))

    seasonal.main(["a", "b", "--sum", "--density"])

    _, top_axis, _ = plt.gcf().axes
    colours = plt.rcParams["axes.prop_cycle"].by_key()["color"]
    used = {
        matplotlib.colors.to_hex(patch.get_facecolor())
        for patch in top_axis.patches
    }
    assert used == {
        matplotlib.colors.to_hex(colours[1]),
        matplotlib.colors.to_hex(colours[2]),
    }


def test_density_marginals_name_a_single_summed_source(tmp_path, monkeypatch):
    (tmp_path / "a").write_text("2024-01-01 1\n")
    monkeypatch.setenv("TSD_DIR", str(tmp_path))

    seasonal.main(["a", "--sum", "--density"])

    _, top_axis, _ = plt.gcf().axes
    assert top_axis.get_legend_handles_labels()[1] == ["a"]


def test_density_from_sidecar_and_warnings(tmp_path, monkeypatch, capsys):
    (tmp_path / "a").write_text("2024-01-01 1\n")
    (tmp_path / "a.cfg").write_text("density=on\ny_range=data\ndensty=1\n")
    monkeypatch.setenv("TSD_DIR", str(tmp_path))

    seasonal.main(["a"])
    assert len(plt.gcf().axes) == 3
    seasonal.main(["a", "--no-density"])
    assert len(plt.gcf().axes) == 1

    err = capsys.readouterr().err
    # y_range belongs to tsd-plot; only the typo is reported.
    assert "y_range" not in err
    assert "unknown setting 'densty' (did you mean density?)" in err
