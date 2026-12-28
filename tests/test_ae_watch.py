"""Tests for ae_watch.

Fixtures are tiny test-only examples of the published CSV and page
shapes. Project data comes from the live NHS England files. The only
mocking is at the HTTP transport boundary.
"""

import importlib.util
import json
import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "ae_watch", Path(__file__).resolve().parent.parent / "ae_watch.py"
)
mod = importlib.util.module_from_spec(_spec)
sys.modules["ae_watch"] = mod
_spec.loader.exec_module(mod)

HEADER = ",".join(mod.REQUIRED_COLUMNS)


def csv_row(period, code, parent, name, numbers):
    assert len(numbers) == len(mod.NUMERIC_COLUMNS)
    return ",".join([period, code, parent, name] + [str(n) for n in numbers])


def month_csv(period, scale=1):
    """Two providers plus a TOTAL row, in the published column shape."""
    provider_a = [100 * scale, 0, 50, 10, 0, 0,
                  40 * scale, 0, 5, 2, 0, 0,
                  8, 3,
                  30, 0, 1, 4]
    provider_b = [200 * scale, 20, 0, 0, 0, 0,
                  100 * scale, 2, 0, 0, 0, 0,
                  12, 5,
                  60, 1, 0, 6]
    total = [a + b for a, b in zip(provider_a, provider_b)]
    lines = [
        HEADER,
        csv_row(period, "RA1", "NHS ENGLAND NORTH WEST", "EXAMPLE TRUST A", provider_a),
        csv_row(period, "RB2", "NHS ENGLAND LONDON", "EXAMPLE TRUST B", provider_b),
        csv_row("TOTAL", "TOTAL", "TOTAL", "TOTAL", total),
    ]
    return "\n".join(lines) + "\n"


class ParseTests(unittest.TestCase):
    def test_parses_providers_and_total_separately(self):
        month = mod.parse_month_csv(month_csv("MSitAE-NOVEMBER-2026"), "test://nov")
        self.assertEqual(month.label, "2026-11")
        self.assertEqual(len(month.providers), 2)
        self.assertEqual(month.total_row.org_code, "TOTAL")

    def test_england_totals_exclude_total_row(self):
        month = mod.parse_month_csv(month_csv("MSitAE-NOVEMBER-2026"), "test://nov")
        summary = mod.month_summary(month)
        self.assertEqual(summary["attendances_all_types_incl_booked"], 380)
        self.assertEqual(summary["waited_12_plus_h_from_decision_to_admit"], 8)
        self.assertAlmostEqual(summary["within_4h_percent_all_types"], 60.79)

    def test_reconciliation_exact_when_total_matches(self):
        month = mod.parse_month_csv(month_csv("MSitAE-NOVEMBER-2026"), "test://nov")
        result = mod.reconciliation(month)
        self.assertEqual(result["max_absolute_difference"], 0)
        self.assertEqual(result["columns_with_nonzero_difference"], {})

    def test_missing_column_fails_loudly(self):
        text = month_csv("MSitAE-NOVEMBER-2026").replace("Org Code", "Code", 1)
        with self.assertRaises(mod.LiveDataError):
            mod.parse_month_csv(text, "test://bad")

    def test_non_integer_value_fails_loudly(self):
        text = month_csv("MSitAE-NOVEMBER-2026").replace(",100,", ",many,", 1)
        with self.assertRaises(mod.LiveDataError):
            mod.parse_month_csv(text, "test://bad")

    def test_missing_total_row_fails_loudly(self):
        lines = month_csv("MSitAE-NOVEMBER-2026").splitlines()[:-1]
        with self.assertRaises(mod.LiveDataError):
            mod.parse_month_csv("\n".join(lines), "test://bad")

    def test_duplicate_org_code_fails_loudly(self):
        text = month_csv("MSitAE-NOVEMBER-2026").replace("RB2", "RA1")
        with self.assertRaises(mod.LiveDataError):
            mod.parse_month_csv(text, "test://bad")

    def test_extra_columns_are_recorded_not_fatal(self):
        lines = month_csv("MSitAE-NOVEMBER-2026").splitlines()
        lines[0] += ",trailing"
        lines = [lines[0]] + [line + "," for line in lines[1:]]
        month = mod.parse_month_csv("\n".join(lines), "test://extra")
        self.assertEqual(month.extra_columns, ["trailing"])


class SeriesTests(unittest.TestCase):
    def _months(self, periods):
        return [
            mod.parse_month_csv(month_csv(period), f"test://{period}")
            for period in periods
        ]

    def test_gap_in_series_fails_loudly(self):
        periods = []
        year, month = 2025, 1
        for _ in range(20):
            name = [k for k, v in mod.MONTH_NAMES.items() if v == month][0]
            periods.append(f"MSitAE-{name}-{year}")
            month += 1
            if month == 13:
                month, year = 1, year + 1
        del periods[5]
        with self.assertRaises(mod.LiveDataError):
            mod.check_series(self._months(periods))

    def test_too_few_months_fails_loudly(self):
        with self.assertRaises(mod.LiveDataError):
            mod.check_series(self._months(["MSitAE-NOVEMBER-2026"]))


class DiscoveryTests(unittest.TestCase):
    def test_financial_year_labels(self):
        self.assertEqual(
            mod.financial_year_labels(date(2026, 12, 28)),
            ["2026-27", "2025-26", "2024-25"],
        )
        self.assertEqual(
            mod.financial_year_labels(date(2027, 2, 1))[0], "2026-27"
        )

    def test_discovery_reads_csv_links_from_pages(self):
        def transport(url):
            slug = url.rsplit("slug=", 1)[-1]
            html = f'<a href="https://example.test/{slug}.csv">Monthly</a>'
            return json.dumps([{"content": {"rendered": html}}]).encode()

        csv_urls, page_urls = mod.discover_csv_urls(date(2026, 12, 28), transport)
        self.assertEqual(len(csv_urls), 3)
        self.assertEqual(len(page_urls), 3)
        self.assertIn("2026-27", csv_urls[0])

    def test_discovery_fails_loudly_when_page_missing(self):
        with self.assertRaises(mod.LiveDataError):
            mod.discover_csv_urls(
                date(2026, 12, 28), lambda url: b"[]"
            )

    def test_fetch_failure_is_named_error(self):
        def transport(url):
            raise OSError("connection reset")

        with self.assertRaises(mod.LiveDataError):
            mod.fetch_text("https://example.test/x.csv", transport)


class ForecastTests(unittest.TestCase):
    def test_ols_recovers_trend_and_seasonality(self):
        # Test-only constructed series: level + trend + July bump.
        months = [(i % 12) + 1 for i in range(36)]
        values = [
            100.0 + 2.0 * i + (30.0 if month == 7 else 0.0)
            for i, month in enumerate(months)
        ]
        coefficients = mod.fit_trend_seasonal(values, months)
        predicted = mod.predict_trend_seasonal(coefficients, 36, 1)
        self.assertAlmostEqual(predicted, 100.0 + 72.0, places=4)

    def test_evaluation_reports_all_baselines(self):
        labels = [f"20{24 + i // 12}-{(i % 12) + 1:02d}" for i in range(30)]
        months = [(i % 12) + 1 for i in range(30)]
        values = [1000.0 + 5.0 * i + (50.0 if m == 12 else 0.0)
                  for i, m in enumerate(months)]
        result = mod.evaluate_forecasts(labels, values, months)
        self.assertEqual(len(result["held_out_months"]), 6)
        self.assertEqual(
            set(result["metrics_by_method"]),
            {
                "naive_last_month",
                "seasonal_naive_same_month_last_year",
                "trailing_12_month_mean",
                "trend_seasonal_ols",
            },
        )
        for metrics in result["metrics_by_method"].values():
            self.assertEqual(len(metrics["held_out_errors"]), 6)
            self.assertGreaterEqual(metrics["mae"], 0.0)

    def test_singular_system_fails_loudly(self):
        with self.assertRaises(mod.LiveDataError):
            mod.solve_linear_system([[0.0, 0.0], [0.0, 0.0]], [1.0, 2.0])


class BuildResultsTests(unittest.TestCase):
    def test_build_results_end_to_end_with_mocked_http(self):
        # 24 test-only monthly files served through the transport mock.
        periods = []
        year, month = 2024, 12
        for _ in range(24):
            name = [k for k, v in mod.MONTH_NAMES.items() if v == month][0]
            periods.append((f"MSitAE-{name}-{year}", f"m{year}-{month:02d}.csv"))
            month += 1
            if month == 13:
                month, year = 1, year + 1

        def transport(url):
            if "wp-json" in url:
                if "2026-27" in url:
                    links = "".join(
                        f'<a href="https://example.test/{name}">x</a>'
                        for _, name in periods
                    )
                else:
                    links = '<a href="https://example.test/m2024-12.csv">x</a>'
                return json.dumps(
                    [{"content": {"rendered": links}}]
                ).encode()
            name = url.rsplit("/", 1)[-1]
            period = dict((n, p) for p, n in periods)[name]
            return month_csv(period).encode()

        results = mod.build_results(
            date(2026, 12, 28),
            datetime(2026, 12, 28, tzinfo=timezone.utc),
            transport,
        )
        self.assertEqual(results["source"]["data_vintage_latest_month"], "2026-11")
        self.assertEqual(len(results["monthly_series"]), 24)
        self.assertEqual(
            results["error_analysis"]["reconciliation_months_exact"], 24
        )
        self.assertEqual(
            results["next_month_forecast"]["attendances"]["forecast_month"],
            "2026-12",
        )


if __name__ == "__main__":
    unittest.main()
