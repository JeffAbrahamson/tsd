"""Tests for the time-to-empty backtest."""

from __future__ import annotations

import math
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from tsd import backtest  # noqa: E402
from tsd.backtest import (  # noqa: E402
    Forecast,
    Outcome,
    crps,
    expected_coverage,
    hitting_pit_interval,
    moving_block_interval,
    no_refill_readings,
    origin_indices,
    origin_outcome,
    quantity_observations,
    reading_pit_interval,
    run_backtest,
    usable_intervals,
)

START = date(2025, 1, 1)


def day(offset: int) -> date:
    """Return the date *offset* days after START."""

    return START + timedelta(days=offset)


def rows_of(*pairs):
    """Build rows from ``(day offset, quantity)`` pairs."""

    return [(day(offset), float(quantity)) for offset, quantity in pairs]


# Daily consumption for the synthetic series: whole units, so every
# quantity is an integer and the rounding interval of a reading is exact.
CONSUMPTION = np.array([0, 1, 2, 3, 4])
CONSUMPTION_P = np.array([0.1, 0.2, 0.3, 0.25, 0.15])
# Every probability is a multiple of 1/20, so drawing a slot of this table
# uniformly is the same distribution, and much faster than rng.choice.
CONSUMPTION_TABLE = np.repeat(
    CONSUMPTION, (CONSUMPTION_P * 20).round().astype(int)
)


def consume(rng, size=None):
    """Draw daily consumption."""

    return CONSUMPTION_TABLE[rng.integers(0, len(CONSUMPTION_TABLE), size)]


def synthetic_series(rng, days=240, start=60, refill=None, refill_gap=0):
    """Generate readings of an integer series consumed day by day.

    Readings come every 2 to 6 days and the quantity stays at 0 once it
    gets there.  The series always runs for *days* days: ending it when it
    runs out would make the end of the data depend on the outcome, which
    biases the quantity scores (see "Lead time" in the docs).  With *refill* ``(threshold, amount)``, a reading below
    the threshold is followed by a refill: a second reading of the
    refilled quantity *refill_gap* days later, with that interval's
    consumption taken after the refill.
    """

    quantity = start
    rows = [(day(0), float(quantity))]
    next_reading = int(rng.integers(2, 7))
    offset = 0
    while offset < days:
        offset += 1
        quantity = max(quantity - consume(rng), 0)
        if offset < next_reading:
            continue
        rows.append((day(offset), float(quantity)))
        next_reading = offset + int(rng.integers(2, 7))
        if refill and 0 < quantity < refill[0]:
            quantity += refill[1]
            for _ in range(refill_gap):
                offset += 1
                quantity = max(quantity - consume(rng), 0)
            rows.append((day(offset), float(quantity)))
            next_reading = offset + int(rng.integers(2, 7))
    return rows


def oracle_forecaster(nsims=500, horizon=150):
    """Forecast by simulating the true daily consumption from the origin."""

    def forecast(rows, leads, rng):
        draws = consume(rng, (nsims, horizon))
        paths = rows[-1][1] - np.cumsum(draws, axis=1)
        empty = paths <= 0
        hits = np.where(empty.any(axis=1), empty.argmax(axis=1) + 1.0, np.inf)
        readings = np.maximum(paths[:, np.asarray(leads, dtype=int) - 1], 0)
        return Forecast(hits=hits, readings=readings.T.astype(float))

    return forecast


def pooled_backtest(series_rows, forecaster, rng, min_intervals=1):
    """Backtest several series and pool the per-origin results."""

    results = []
    for rows in series_rows:
        run = run_backtest(rows, forecaster, min_intervals, 150, rng)
        results.extend(run.results)
    return results


class TestNoRefillReadings(unittest.TestCase):
    """Tests for ``no_refill_readings``."""

    def test_refill_after_origin_is_undone(self):
        rows = rows_of((0, 100), (5, 80), (10, 30), (11, 100), (15, 90))
        adjusted = no_refill_readings(rows, 0)
        self.assertEqual(
            [quantity for _, quantity in adjusted], [80, 30, 30, 20]
        )

    def test_refill_before_origin_is_kept(self):
        rows = rows_of((0, 20), (1, 100), (5, 90), (9, 70))
        adjusted = no_refill_readings(rows, 1)
        self.assertEqual([quantity for _, quantity in adjusted], [90, 70])

    def test_can_go_negative(self):
        rows = rows_of((0, 10), (5, 2), (6, 50), (12, 40))
        adjusted = no_refill_readings(rows, 0)
        self.assertEqual([quantity for _, quantity in adjusted], [2, 2, -8])


class TestOriginOutcome(unittest.TestCase):
    """Tests for ``origin_outcome``."""

    def test_resolved_interval_runs_from_last_positive_reading(self):
        adjusted = rows_of((5, 40), (12, 10), (20, 0), (25, 0))
        outcome = origin_outcome(day(0), adjusted)
        self.assertEqual((outcome.lower, outcome.upper), (12.0, 20.0))
        self.assertTrue(outcome.resolved)

    def test_immediate_zero_starts_at_the_origin(self):
        outcome = origin_outcome(day(0), rows_of((9, 0)))
        self.assertEqual((outcome.lower, outcome.upper), (0.0, 9.0))

    def test_negative_no_refill_reading_counts_as_empty(self):
        outcome = origin_outcome(day(0), rows_of((4, 3), (8, -2)))
        self.assertEqual((outcome.lower, outcome.upper), (4.0, 8.0))

    def test_unresolved_is_censored_at_last_reading(self):
        outcome = origin_outcome(day(0), rows_of((5, 40), (12, 10)))
        self.assertFalse(outcome.resolved)
        self.assertEqual(outcome.lower, 12.0)
        self.assertEqual(outcome.text(), ">12")


class TestQuantityObservations(unittest.TestCase):
    """Tests for ``quantity_observations``."""

    def test_clips_skips_same_day_and_respects_horizon(self):
        adjusted = rows_of((0, 50), (3, 40), (7, -5), (7, -6), (30, -20))
        leads, values = quantity_observations(day(0), adjusted, 10)
        np.testing.assert_array_equal(leads, [3, 7])
        np.testing.assert_array_equal(values, [40.0, 0.0])


class TestOriginIndices(unittest.TestCase):
    """Tests for ``origin_indices`` and ``usable_intervals``."""

    def test_usable_intervals_skip_rises_and_same_day(self):
        rows = rows_of((0, 100), (5, 90), (5, 85), (8, 100), (12, 100))
        self.assertEqual(usable_intervals(rows), 2)

    def test_reading_superseded_the_same_day_is_not_an_origin(self):
        rows = rows_of((0, 30), (5, 20), (10, 3), (10, 0), (12, 0))
        self.assertEqual(origin_indices(rows, 1), [1])

    def test_origins_need_history_a_positive_reading_and_a_future(self):
        rows = rows_of((0, 30), (5, 20), (10, 0), (11, 30), (15, 25))
        self.assertEqual(origin_indices(rows, 1), [1, 3])
        self.assertEqual(origin_indices(rows, 2), [3])


class TestScoring(unittest.TestCase):
    """Tests for the scoring helpers."""

    def test_hitting_pit_interval(self):
        hits = np.array([1.0, 2.0, 3.0, 4.0, np.inf])
        self.assertEqual(
            hitting_pit_interval(hits, Outcome(1.0, 3.0)), (0.2, 0.6)
        )
        self.assertEqual(
            hitting_pit_interval(hits, Outcome(4.0, math.inf)), (0.8, 1.0)
        )

    def test_outcomes_beyond_the_horizon_widen_the_bracket(self):
        hits = np.array([5.0, 10.0, np.inf, np.inf])
        self.assertEqual(
            hitting_pit_interval(hits, Outcome(20.0, 45.0), horizon=30.0),
            (0.5, 1.0),
        )
        self.assertEqual(
            hitting_pit_interval(hits, Outcome(40.0, 45.0), horizon=30.0),
            (0.5, 1.0),
        )

    def test_typical_days_counts_medians_beyond_the_horizon(self):
        self.assertEqual(backtest.typical_days([10, 12, 15]), 12)
        self.assertEqual(
            backtest.typical_days([10, 12, math.inf, math.inf, math.inf]),
            math.inf,
        )

    def test_reading_pit_interval(self):
        samples = np.array([0.0, 0.0, 3.0, 4.0, 5.0])
        self.assertEqual(reading_pit_interval(samples, 0.0), (0.0, 0.4))
        self.assertEqual(reading_pit_interval(samples, 4.0), (0.6, 0.8))

    def test_expected_coverage(self):
        band = (0.25, 0.75)
        self.assertEqual(expected_coverage(0.0, 1.0, band), 0.5)
        self.assertEqual(expected_coverage(0.8, 1.0, band), 0.0)
        self.assertEqual(expected_coverage(0.5, 0.5, band), 1.0)
        self.assertEqual(expected_coverage(0.9, 0.9, band), 0.0)

    def test_crps_matches_the_definition(self):
        rng = np.random.default_rng(0)
        samples = rng.normal(size=50)
        brute = np.mean(np.abs(samples - 0.3)) - 0.5 * np.mean(
            np.abs(samples[:, None] - samples[None, :])
        )
        self.assertAlmostEqual(crps(samples, 0.3), brute)

    def test_crps_of_a_point_forecast_is_absolute_error(self):
        self.assertAlmostEqual(crps(np.full(10, 4.0), 1.5), 2.5)

    def test_block_interval_of_constant_values(self):
        days = np.arange(0.0, 200.0, 5.0)
        interval = moving_block_interval(
            days, np.full(len(days), 2.0), 30, np.random.default_rng(1)
        )
        self.assertEqual((interval.low, interval.high), (2.0, 2.0))
        self.assertTrue(interval.reliable)

    def test_reliability_needs_five_whole_blocks(self):
        rng = np.random.default_rng(1)
        values = np.arange(6.0)
        four = moving_block_interval(
            np.linspace(0.0, 4.9 * 30, 6), values, 30, rng
        )
        five = moving_block_interval(
            np.linspace(0.0, 5.0 * 30, 6), values, 30, rng
        )
        self.assertFalse(four.reliable)
        self.assertTrue(five.reliable)

    def test_few_blocks_are_flagged(self):
        days = np.arange(0.0, 20.0, 5.0)
        interval = moving_block_interval(
            days, np.arange(4.0), 30, np.random.default_rng(1)
        )
        self.assertFalse(interval.reliable)


class TestRunCli(unittest.TestCase):
    """Tests for ``run_cli``."""

    def test_each_series_gets_its_own_forecaster(self):
        made = []

        def make():
            made.append(1)
            return oracle_forecaster(nsims=50)

        rows = synthetic_series(np.random.default_rng(1), days=40)
        with open(os.devnull, "w") as sink:
            stdout = sys.stdout
            sys.stdout = sink
            try:
                status = backtest.run_cli(
                    [("a", rows, None, ""), ("b", rows, None, "")],
                    make,
                    "oracle",
                    1,
                    150,
                    np.random.default_rng(2),
                    "settings",
                )
            finally:
                sys.stdout = stdout
        self.assertEqual(status, 0)
        self.assertEqual(len(made), 2)


class TestOracleCalibration(unittest.TestCase):
    """An oracle that simulates the true process must look calibrated.

    Any systematic deviation here is a bug in the backtest itself, not in
    a model.
    """

    @classmethod
    def setUpClass(cls):
        rng = np.random.default_rng(20261207)
        cls.series = [synthetic_series(rng, days=90) for _ in range(150)]
        cls.results = pooled_backtest(
            cls.series, oracle_forecaster(), np.random.default_rng(1)
        )

    def test_has_enough_resolved_origins(self):
        resolved = sum(r.outcome.resolved for r in self.results)
        self.assertGreater(resolved, 600)

    def test_hitting_time_pit_is_uniform(self):
        pits = np.array([r.pit for r in self.results])
        self.assertAlmostEqual(pits.mean(), 0.5, delta=0.03)
        deciles = np.histogram(pits, bins=10, range=(0, 1))[0] / len(pits)
        self.assertLess(np.abs(deciles - 0.1).max(), 0.035, deciles)

    def test_hitting_time_coverage_is_nominal(self):
        coverage = np.mean([r.coverage for r in self.results], axis=0)
        self.assertAlmostEqual(coverage[0], 0.5, delta=0.04)
        self.assertAlmostEqual(coverage[1], 0.8, delta=0.03)

    def test_quantity_pit_is_uniform(self):
        pits = np.concatenate([r.quantity_pit for r in self.results])
        self.assertAlmostEqual(pits.mean(), 0.5, delta=0.02)
        coverage = np.concatenate([r.quantity_coverage for r in self.results])
        self.assertAlmostEqual(coverage[:, 0].mean(), 0.5, delta=0.03)
        self.assertAlmostEqual(coverage[:, 1].mean(), 0.8, delta=0.03)


class TestRefillAdjustment(unittest.TestCase):
    """Refills must not change the oracle's calibration when undone exactly.

    Recorded on the same day as the reading before it, with nothing used
    in between, a refill is undone exactly by the no-refill series.  A
    later refill reading hides some consumption, so the no-refill series
    runs out late and the PIT drifts upwards.
    """

    def mean_pit(self, refill_gap):
        rng = np.random.default_rng(7)
        series = [
            synthetic_series(
                rng, days=120, refill=(15, 40), refill_gap=refill_gap
            )
            for _ in range(40)
        ]
        results = pooled_backtest(
            series, oracle_forecaster(), np.random.default_rng(2)
        )
        self.assertTrue(any(r.outcome.resolved for r in results))
        return np.mean([r.pit for r in results]), results

    def test_same_day_refill_keeps_calibration(self):
        mean, results = self.mean_pit(refill_gap=0)
        self.assertAlmostEqual(mean, 0.5, delta=0.03)
        coverage = np.mean([r.coverage for r in results], axis=0)
        self.assertAlmostEqual(coverage[1], 0.8, delta=0.04)

    def test_consumption_across_a_refill_shows_late_bias(self):
        exact, _ = self.mean_pit(refill_gap=0)
        late, _ = self.mean_pit(refill_gap=4)
        self.assertGreater(late, exact + 0.05)


class TestEmpiricalModelOnItsOwnData(unittest.TestCase):
    """tsd-mc-time-to-empty on data that matches its own assumptions.

    With a reading every day, each historical daily rate is a real day's
    consumption, which is what the model resamples.  The model still
    treats its history as the true distribution and ignores the error in
    it, which widens the real spread by roughly sqrt(1 + remaining days /
    history days).  Origins here have at least 120 days of history and at
    most about 30 days left, so 80% intervals should cover about 75%.
    """

    def test_is_roughly_calibrated_with_long_histories(self):
        from tsd import mc_time_to_empty as mc

        rng = np.random.default_rng(11)
        series = []
        for _ in range(25):
            quantity = 300
            rows = [(day(0), float(quantity))]
            offset = 0
            while quantity > 0:
                offset += 1
                quantity = max(quantity - consume(rng), 0)
                rows.append((day(offset), float(quantity)))
            series.append(rows)

        class Opt:
            recency_sigma = 60.0
            recency_amplitude = 0.0
            nsims = 500
            max_days = 150

        results = pooled_backtest(
            series,
            mc.make_forecaster(Opt),
            np.random.default_rng(3),
            min_intervals=120,
        )
        self.assertGreater(len(results), 300)
        pits = np.array([r.pit for r in results])
        coverage = np.mean([r.coverage for r in results], axis=0)
        self.assertAlmostEqual(pits.mean(), 0.5, delta=0.05)
        self.assertGreater(coverage[1], 0.68)
        self.assertLess(coverage[1], 0.85)


SERIES_TEXT = "\n".join(
    f"{d.isoformat()} {int(q)}"
    for d, q in synthetic_series(
        np.random.default_rng(5), days=200, start=80, refill=(20, 60)
    )
)


def run_module(module, *args, files=None):
    """Run a command with --backtest on temporary series files.

    A series whose text is None is named but has no file.
    """

    files = files or {"syn": SERIES_TEXT}
    with tempfile.TemporaryDirectory() as directory:
        for name, text in files.items():
            if text is None:
                continue
            with open(
                os.path.join(directory, name), "w", encoding="utf-8"
            ) as fh:
                fh.write(text + "\n")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT / "src")
        env["TSD_DIR"] = directory
        return subprocess.run(
            [
                sys.executable,
                "-m",
                module,
                *files.keys(),
                "--backtest",
                "--as-of",
                "2026-06-01",
                "--nsims",
                "300",
                "--seed",
                "1",
                *args,
            ],
            capture_output=True,
            text=True,
            env=env,
        )


class TestCommandLine(unittest.TestCase):
    """Both commands accept --backtest."""

    MODULES = ("tsd.time_to_empty", "tsd.mc_time_to_empty")

    def test_single_series_report(self):
        for module in self.MODULES:
            with self.subTest(module=module):
                result = run_module(module)
                self.assertEqual(result.returncode, 0, msg=result.stderr)
                self.assertIn("=== Backtest: syn", result.stdout)
                self.assertIn("Mean log score", result.stdout)
                self.assertIn("Quantity at later readings", result.stdout)
                self.assertIn("Origin       Quantity", result.stdout)
                self.assertNotIn("all series pooled", result.stdout)

    def test_several_series_are_pooled(self):
        files = {"a": SERIES_TEXT, "b": SERIES_TEXT}
        for module in self.MODULES:
            with self.subTest(module=module):
                result = run_module(module, files=files)
                self.assertEqual(result.returncode, 0, msg=result.stderr)
                self.assertIn("all series pooled (2 series", result.stdout)
                self.assertNotIn("Origin       Quantity", result.stdout)

    def test_series_without_origins_is_explained(self):
        for module in self.MODULES:
            with self.subTest(module=module):
                result = run_module(
                    module, files={"short": "2026-01-01 10\n2026-01-05 8"}
                )
                self.assertEqual(result.returncode, 0, msg=result.stderr)
                self.assertIn("No forecast origins", result.stdout)

    def test_missing_series_is_reported_and_fails(self):
        for module in self.MODULES:
            with self.subTest(module=module):
                result = run_module(
                    module, files={"syn": SERIES_TEXT, "nosuch": None}
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn(
                    "ERROR: no series matching 'nosuch'", result.stdout
                )
                self.assertIn("all series pooled (1 series", result.stdout)

    def test_step_must_divide_a_day(self):
        result = run_module("tsd.time_to_empty", "--dt-forward", "2")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--dt-forward must divide one day", result.stderr)
        result = run_module("tsd.time_to_empty", "--dt-forward", "0.5")
        self.assertEqual(result.returncode, 0, msg=result.stderr)

    def test_display_options_are_rejected(self):
        for module in self.MODULES:
            with self.subTest(module=module):
                result = run_module(module, "--quantiles", "0.05,0.95")
                self.assertEqual(result.returncode, 2)
                self.assertIn("--quantiles only affect", result.stderr)

    def test_readings_after_as_of_are_noted(self):
        as_of = day(150).isoformat()
        result = run_module("tsd.time_to_empty", "--as-of", as_of)
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertIn(f"dated after {as_of} ignored.", result.stdout)

    def test_min_intervals_must_be_positive(self):
        for module in self.MODULES:
            with self.subTest(module=module):
                result = run_module(module, "--min-intervals", "0")
                self.assertEqual(result.returncode, 2)
                self.assertIn("--min-intervals", result.stderr)

    def test_backtest_defaults_to_fewer_simulations(self):
        self.assertEqual(backtest.resolve_nsims(None, True, 20000), 2000)
        self.assertEqual(backtest.resolve_nsims(None, False, 20000), 20000)
        self.assertEqual(backtest.resolve_nsims(50, True, 20000), 50)


if __name__ == "__main__":
    unittest.main(verbosity=2)
