"""AE-Watch UK: live public NHS England A&E aggregate statistics.

Data source (public, aggregate only, Open Government Licence v3.0):
NHS England "A&E Attendances and Emergency Admissions" monthly provider
level CSV files, discovered at run time from the official statistics
pages through the site WordPress JSON API. No patient level data and no
internal NHS data are used.

There is no substitute data path. Any fetch, schema or validation
failure raises LiveDataError and nothing is written.

Pure analysis functions take parsed records; network and file I/O live
at the edges (fetch_text, main).
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import statistics
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Optional

PAGE_URL = (
    "https://www.england.nhs.uk/statistics/statistical-work-areas/"
    "ae-waiting-times-and-activity/"
    "ae-attendances-and-emergency-admissions-{fy}/"
)
WP_JSON_URL = "https://www.england.nhs.uk/statistics/wp-json/wp/v2/pages?slug={slug}"
USER_AGENT = "ae-watch-uk/2.0 (public NHS England A&E statistics reader)"
HELD_OUT_MONTHS = 6
MIN_MONTHS = 19
TRUST_MIN_TYPE1_ATTENDANCES = 5000

ATTENDANCE_COLUMNS = [
    "A&E attendances Type 1",
    "A&E attendances Type 2",
    "A&E attendances Other A&E Department",
    "A&E attendances Booked Appointments Type 1",
    "A&E attendances Booked Appointments Type 2",
    "A&E attendances Booked Appointments Other Department",
]
OVER_4H_COLUMNS = [
    "Attendances over 4hrs Type 1",
    "Attendances over 4hrs Type 2",
    "Attendances over 4hrs Other Department",
    "Attendances over 4hrs Booked Appointments Type 1",
    "Attendances over 4hrs Booked Appointments Type 2",
    "Attendances over 4hrs Booked Appointments Other Department",
]
WAIT_4_TO_12_COLUMN = "Patients who have waited 4-12 hs from DTA to admission"
WAIT_12_PLUS_COLUMN = "Patients who have waited 12+ hrs from DTA to admission"
ADMISSION_COLUMNS = [
    "Emergency admissions via A&E - Type 1",
    "Emergency admissions via A&E - Type 2",
    "Emergency admissions via A&E - Other A&E department",
    "Other emergency admissions",
]
NUMERIC_COLUMNS = ATTENDANCE_COLUMNS + OVER_4H_COLUMNS + [
    WAIT_4_TO_12_COLUMN,
    WAIT_12_PLUS_COLUMN,
] + ADMISSION_COLUMNS
REQUIRED_COLUMNS = ["Period", "Org Code", "Parent Org", "Org name"] + NUMERIC_COLUMNS

MONTH_NAMES = {
    name: index + 1
    for index, name in enumerate(
        [
            "JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE",
            "JULY", "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER",
        ]
    )
}

Transport = Callable[[str], bytes]


class LiveDataError(RuntimeError):
    """Raised loudly when live source data cannot be fetched or trusted."""


@dataclass
class ProviderRow:
    org_code: str
    parent_org: str
    org_name: str
    values: dict[str, int]

    def total(self, columns: list[str]) -> int:
        return sum(self.values[column] for column in columns)


@dataclass
class MonthData:
    year: int
    month: int
    source_url: str
    providers: list[ProviderRow]
    total_row: ProviderRow
    extra_columns: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"{self.year:04d}-{self.month:02d}"

    @property
    def index(self) -> int:
        return self.year * 12 + (self.month - 1)

    def england(self, columns: list[str]) -> int:
        return sum(provider.total(columns) for provider in self.providers)


# ==========================================================================
# I/O edge: fetching
# ==========================================================================

def fetch_text(url: str, transport: Optional[Transport] = None) -> str:
    """Fetch one URL as text. Raises LiveDataError on any failure."""
    if transport is not None:
        try:
            raw = transport(url)
        except LiveDataError:
            raise
        except Exception as exc:  # transport boundary
            raise LiveDataError(f"fetch failed for {url}: {exc}") from exc
    else:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                status = response.getcode()
                raw = response.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LiveDataError(f"fetch failed for {url}: {exc}") from exc
        if status != 200:
            raise LiveDataError(f"fetch failed for {url}: HTTP {status}")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise LiveDataError(f"response from {url} is not UTF-8 text: {exc}") from exc


def financial_year_labels(today: date, count: int = 3) -> list[str]:
    """UK financial year labels, newest first, e.g. 2026-27."""
    start_year = today.year if today.month >= 4 else today.year - 1
    return [
        f"{start_year - offset}-{(start_year - offset + 1) % 100:02d}"
        for offset in range(count)
    ]


def discover_csv_urls(
    today: date, transport: Optional[Transport] = None
) -> tuple[list[str], list[str]]:
    """Return (csv urls, statistics page urls) from the official pages."""
    csv_urls: list[str] = []
    page_urls: list[str] = []
    for fy in financial_year_labels(today):
        slug = f"ae-attendances-and-emergency-admissions-{fy}"
        page_urls.append(PAGE_URL.format(fy=fy))
        payload = fetch_text(WP_JSON_URL.format(slug=slug), transport)
        try:
            pages = json.loads(payload)
            html = pages[0]["content"]["rendered"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LiveDataError(
                f"statistics page lookup failed for slug {slug}: {exc}"
            ) from exc
        found = re.findall(r'href="([^"]+\.csv)"', html)
        if not found:
            raise LiveDataError(f"no monthly CSV links found on page for {fy}")
        for url in found:
            if url not in csv_urls:
                csv_urls.append(url)
    return csv_urls, page_urls


# ==========================================================================
# Pure parsing and validation
# ==========================================================================

def _parse_period(period: str, source_url: str) -> tuple[int, int]:
    match = re.fullmatch(r"MSitAE-([A-Z]+)-(\d{4})", period.strip())
    if not match or match.group(1) not in MONTH_NAMES:
        raise LiveDataError(
            f"unrecognised Period value {period!r} in {source_url}"
        )
    return int(match.group(2)), MONTH_NAMES[match.group(1)]


def _parse_row(row: dict, source_url: str) -> ProviderRow:
    org_code = (row.get("Org Code") or "").strip()
    org_name = (row.get("Org name") or "").strip()
    if not org_code or not org_name:
        raise LiveDataError(f"row with missing org code or name in {source_url}")
    values: dict[str, int] = {}
    for column in NUMERIC_COLUMNS:
        text = (row.get(column) or "").strip().replace(",", "")
        try:
            value = int(text)
        except ValueError as exc:
            raise LiveDataError(
                f"non-integer value {text!r} for {column!r}, org {org_code}, "
                f"in {source_url}"
            ) from exc
        if value < 0:
            raise LiveDataError(
                f"negative value {value} for {column!r}, org {org_code}, "
                f"in {source_url}"
            )
        values[column] = value
    return ProviderRow(
        org_code=org_code,
        parent_org=(row.get("Parent Org") or "").strip(),
        org_name=org_name,
        values=values,
    )


def parse_month_csv(text: str, source_url: str) -> MonthData:
    """Parse and validate one monthly provider CSV. Loud on any defect."""
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise LiveDataError(f"empty CSV from {source_url}")
    missing = [column for column in REQUIRED_COLUMNS if column not in reader.fieldnames]
    if missing:
        raise LiveDataError(f"CSV from {source_url} is missing columns: {missing}")
    extra = list(
        dict.fromkeys(
            name for name in reader.fieldnames if name not in REQUIRED_COLUMNS
        )
    )

    providers: list[ProviderRow] = []
    total_rows: list[ProviderRow] = []
    periods: set[tuple[int, int]] = set()
    seen_codes: set[str] = set()
    for row in reader:
        if not any((value or "").strip() for value in row.values() if value):
            continue
        parsed = _parse_row(row, source_url)
        if parsed.org_code.upper() == "TOTAL":
            total_rows.append(parsed)
            continue
        if parsed.org_code in seen_codes:
            raise LiveDataError(
                f"duplicate org code {parsed.org_code} in {source_url}"
            )
        seen_codes.add(parsed.org_code)
        periods.add(_parse_period(row.get("Period") or "", source_url))
        providers.append(parsed)

    if len(total_rows) != 1:
        raise LiveDataError(
            f"expected exactly one TOTAL row in {source_url}, found {len(total_rows)}"
        )
    if not providers:
        raise LiveDataError(f"no provider rows in {source_url}")
    if len(periods) != 1:
        raise LiveDataError(
            f"provider rows span multiple periods {sorted(periods)} in {source_url}"
        )
    year, month = periods.pop()
    return MonthData(
        year=year,
        month=month,
        source_url=source_url,
        providers=providers,
        total_row=total_rows[0],
        extra_columns=extra,
    )


def check_series(months: list[MonthData]) -> list[MonthData]:
    """Sort months and require a continuous monthly series."""
    ordered = sorted(months, key=lambda item: item.index)
    labels = [item.label for item in ordered]
    if len(set(labels)) != len(labels):
        raise LiveDataError(f"duplicate months in series: {labels}")
    if len(ordered) < MIN_MONTHS:
        raise LiveDataError(
            f"only {len(ordered)} months available, need at least {MIN_MONTHS}"
        )
    for previous, current in zip(ordered, ordered[1:]):
        if current.index != previous.index + 1:
            raise LiveDataError(
                f"gap in monthly series between {previous.label} and {current.label}"
            )
    return ordered


# ==========================================================================
# Pure analysis
# ==========================================================================

def within_4h_percent(attendances: int, over_4h: int) -> float:
    if attendances <= 0:
        raise LiveDataError("within-4-hours percent needs positive attendances")
    return round(100.0 * (1.0 - over_4h / attendances), 2)


def month_summary(month: MonthData) -> dict:
    attendances = month.england(ATTENDANCE_COLUMNS)
    over_4h = month.england(OVER_4H_COLUMNS)
    type1_att = month.england([ATTENDANCE_COLUMNS[0], ATTENDANCE_COLUMNS[3]])
    type1_over = month.england([OVER_4H_COLUMNS[0], OVER_4H_COLUMNS[3]])
    return {
        "month": month.label,
        "providers": len(month.providers),
        "attendances_all_types_incl_booked": attendances,
        "over_4h_all_types_incl_booked": over_4h,
        "within_4h_percent_all_types": within_4h_percent(attendances, over_4h),
        "attendances_type1_incl_booked": type1_att,
        "within_4h_percent_type1": within_4h_percent(type1_att, type1_over),
        "waited_4_to_12h_from_decision_to_admit": month.england([WAIT_4_TO_12_COLUMN]),
        "waited_12_plus_h_from_decision_to_admit": month.england([WAIT_12_PLUS_COLUMN]),
        "emergency_admissions_total": month.england(ADMISSION_COLUMNS),
        "source_url": month.source_url,
    }


def reconciliation(month: MonthData) -> dict:
    """Provider sums against the published TOTAL row, column by column."""
    differences = {
        column: month.england([column]) - month.total_row.values[column]
        for column in NUMERIC_COLUMNS
    }
    nonzero = {column: diff for column, diff in differences.items() if diff != 0}
    return {
        "month": month.label,
        "columns_checked": len(NUMERIC_COLUMNS),
        "columns_with_nonzero_difference": nonzero,
        "max_absolute_difference": max(abs(diff) for diff in differences.values()),
    }


def latest_month_detail(month: MonthData) -> dict:
    regions: dict[str, dict] = {}
    for provider in month.providers:
        bucket = regions.setdefault(
            provider.parent_org, {"attendances": 0, "over_4h": 0, "providers": 0}
        )
        bucket["attendances"] += provider.total(ATTENDANCE_COLUMNS)
        bucket["over_4h"] += provider.total(OVER_4H_COLUMNS)
        bucket["providers"] += 1
    region_rows = [
        {
            "region": name,
            "providers": bucket["providers"],
            "attendances": bucket["attendances"],
            "within_4h_percent": within_4h_percent(
                bucket["attendances"], bucket["over_4h"]
            ),
        }
        for name, bucket in sorted(regions.items())
        if bucket["attendances"] > 0
    ]

    trust_rows = []
    for provider in month.providers:
        type1_att = provider.total([ATTENDANCE_COLUMNS[0], ATTENDANCE_COLUMNS[3]])
        if type1_att < TRUST_MIN_TYPE1_ATTENDANCES:
            continue
        type1_over = provider.total([OVER_4H_COLUMNS[0], OVER_4H_COLUMNS[3]])
        trust_rows.append(
            {
                "org_code": provider.org_code,
                "org_name": provider.org_name,
                "region": provider.parent_org,
                "type1_attendances_incl_booked": type1_att,
                "within_4h_percent_type1": within_4h_percent(type1_att, type1_over),
                "waited_12_plus_h": provider.values[WAIT_12_PLUS_COLUMN],
            }
        )
    trust_rows.sort(key=lambda row: row["within_4h_percent_type1"])
    percents = [row["within_4h_percent_type1"] for row in trust_rows]

    liverpool = []
    for provider in month.providers:
        if "LIVERPOOL" not in provider.org_name.upper():
            continue
        att = provider.total(ATTENDANCE_COLUMNS)
        over = provider.total(OVER_4H_COLUMNS)
        liverpool.append(
            {
                "org_code": provider.org_code,
                "org_name": provider.org_name,
                "attendances_all_types_incl_booked": att,
                "within_4h_percent_all_types": (
                    within_4h_percent(att, over) if att > 0 else None
                ),
                "waited_12_plus_h": provider.values[WAIT_12_PLUS_COLUMN],
            }
        )

    return {
        "month": month.label,
        "regions": region_rows,
        "trusts_with_at_least_5000_type1_attendances": len(trust_rows),
        "trust_type1_within_4h_percent_median": (
            round(statistics.median(percents), 2) if percents else None
        ),
        "trusts_meeting_95_percent_type1": sum(1 for value in percents if value >= 95.0),
        "lowest_5_trusts_type1": trust_rows[:5],
        "highest_5_trusts_type1": list(reversed(trust_rows[-5:])),
        "liverpool_providers": liverpool,
        "providers_with_zero_attendances": sum(
            1
            for provider in month.providers
            if provider.total(ATTENDANCE_COLUMNS) == 0
        ),
    }


def data_quality(months: list[MonthData]) -> dict:
    over_exceeds = 0
    for month in months:
        for provider in month.providers:
            for att_column, over_column in zip(ATTENDANCE_COLUMNS, OVER_4H_COLUMNS):
                if provider.values[over_column] > provider.values[att_column]:
                    over_exceeds += 1
    first_codes = {provider.org_code for provider in months[0].providers}
    last_codes = {provider.org_code for provider in months[-1].providers}
    return {
        "months": len(months),
        "provider_count_min": min(len(month.providers) for month in months),
        "provider_count_max": max(len(month.providers) for month in months),
        "org_codes_only_in_first_month": sorted(first_codes - last_codes),
        "org_codes_only_in_latest_month": sorted(last_codes - first_codes),
        "provider_month_type_cells_where_over_4h_exceeds_attendances": over_exceeds,
        "files_with_extra_columns": {
            month.label: month.extra_columns
            for month in months
            if month.extra_columns
        },
        "reconciliation": [reconciliation(month) for month in months],
    }


# ==========================================================================
# Forecast evaluation: rolling one-step-ahead on held-out months
# ==========================================================================

def solve_linear_system(matrix: list[list[float]], vector: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting. Loud if singular."""
    size = len(vector)
    rows = [row[:] + [vector[i]] for i, row in enumerate(matrix)]
    for column in range(size):
        pivot = max(range(column, size), key=lambda r: abs(rows[r][column]))
        if abs(rows[pivot][column]) < 1e-12:
            raise LiveDataError("singular design matrix in trend-seasonal model")
        rows[column], rows[pivot] = rows[pivot], rows[column]
        divisor = rows[column][column]
        rows[column] = [value / divisor for value in rows[column]]
        for other in range(size):
            if other != column and rows[other][column] != 0.0:
                factor = rows[other][column]
                rows[other] = [
                    value - factor * pivot_value
                    for value, pivot_value in zip(rows[other], rows[column])
                ]
    return [rows[i][size] for i in range(size)]


def _design_row(position: int, calendar_month: int) -> list[float]:
    # Intercept, linear trend, and month indicators for Feb to Dec.
    return [1.0, float(position)] + [
        1.0 if calendar_month == month else 0.0 for month in range(2, 13)
    ]


def fit_trend_seasonal(values: list[float], calendar_months: list[int]) -> list[float]:
    design = [
        _design_row(position, calendar_months[position])
        for position in range(len(values))
    ]
    width = len(design[0])
    normal = [
        [sum(row[i] * row[j] for row in design) for j in range(width)]
        for i in range(width)
    ]
    target = [
        sum(row[i] * values[position] for position, row in enumerate(design))
        for i in range(width)
    ]
    return solve_linear_system(normal, target)


def predict_trend_seasonal(
    coefficients: list[float], position: int, calendar_month: int
) -> float:
    row = _design_row(position, calendar_month)
    return sum(coefficient * value for coefficient, value in zip(coefficients, row))


def forecast_one_step(
    values: list[float], calendar_months: list[int], target_position: int
) -> dict[str, float]:
    """Predict values[target_position] using only earlier observations."""
    if target_position < 12:
        raise LiveDataError("one-step forecast needs at least 12 earlier months")
    train_values = values[:target_position]
    train_months = calendar_months[:target_position]
    coefficients = fit_trend_seasonal(train_values, train_months)
    return {
        "naive_last_month": values[target_position - 1],
        "seasonal_naive_same_month_last_year": values[target_position - 12],
        "trailing_12_month_mean": sum(values[target_position - 12:target_position]) / 12,
        "trend_seasonal_ols": predict_trend_seasonal(
            coefficients, target_position, calendar_months[target_position]
        ),
    }


def evaluate_forecasts(
    labels: list[str], values: list[float], calendar_months: list[int]
) -> dict:
    """Rolling one-step-ahead evaluation on the final held-out months."""
    start = len(values) - HELD_OUT_MONTHS
    methods = [
        "naive_last_month",
        "seasonal_naive_same_month_last_year",
        "trailing_12_month_mean",
        "trend_seasonal_ols",
    ]
    errors: dict[str, list[dict]] = {method: [] for method in methods}
    for position in range(start, len(values)):
        predictions = forecast_one_step(values, calendar_months, position)
        for method in methods:
            errors[method].append(
                {
                    "month": labels[position],
                    "actual": values[position],
                    "predicted": round(predictions[method], 2),
                    "error": round(predictions[method] - values[position], 2),
                }
            )
    summary: dict[str, dict] = {}
    for method in methods:
        rows = errors[method]
        summary[method] = {
            "mae": round(statistics.mean(abs(row["error"]) for row in rows), 2),
            "rmse": round(
                math.sqrt(statistics.mean(row["error"] ** 2 for row in rows)), 2
            ),
            "mape_percent": round(
                100.0
                * statistics.mean(
                    abs(row["error"]) / row["actual"] for row in rows if row["actual"]
                ),
                2,
            ),
            "worst_month_by_absolute_error": max(
                rows, key=lambda row: abs(row["error"])
            ),
            "held_out_errors": rows,
        }
    best = min(methods, key=lambda method: summary[method]["mae"])
    return {
        "held_out_months": labels[start:],
        "training_months_before_first_held_out": start,
        "method": "rolling one-step-ahead, refit each held-out month",
        "metrics_by_method": summary,
        "lowest_mae_method": best,
    }


def next_month_forecast(
    labels: list[str], values: list[float], calendar_months: list[int]
) -> dict:
    next_month = calendar_months[-1] % 12 + 1
    extended_values = values + [0.0]  # placeholder position only, never fitted
    extended_months = calendar_months + [next_month]
    predictions = forecast_one_step(
        extended_values, extended_months, len(values)
    )
    year = int(labels[-1][:4]) + (1 if next_month == 1 else 0)
    return {
        "forecast_month": f"{year:04d}-{next_month:02d}",
        "status": "forecast, not observed data",
        "predictions_by_method": {
            method: round(value, 2) for method, value in predictions.items()
        },
    }


# ==========================================================================
# Assembly and entry point
# ==========================================================================

def build_results(
    today: date,
    retrieved_at: datetime,
    transport: Optional[Transport] = None,
) -> dict:
    csv_urls, page_urls = discover_csv_urls(today, transport)
    months = check_series(
        [parse_month_csv(fetch_text(url, transport), url) for url in csv_urls]
    )
    summaries = [month_summary(month) for month in months]
    labels = [summary["month"] for summary in summaries]
    calendar_months = [month.month for month in months]
    attendances = [
        float(summary["attendances_all_types_incl_booked"]) for summary in summaries
    ]
    within_percent = [
        float(summary["within_4h_percent_all_types"]) for summary in summaries
    ]
    latest, previous, year_ago = summaries[-1], summaries[-2], summaries[-13]

    def change(current: float, base: float) -> dict:
        return {
            "absolute": round(current - base, 2),
            "percent": round(100.0 * (current - base) / base, 2) if base else None,
        }

    attendance_eval = evaluate_forecasts(labels, attendances, calendar_months)
    within_eval = evaluate_forecasts(labels, within_percent, calendar_months)
    quality = data_quality(months)
    reconciled = sum(
        1
        for item in quality["reconciliation"]
        if item["max_absolute_difference"] == 0
    )

    return {
        "project": "ae-watch-uk",
        "source": {
            "publisher": "NHS England",
            "dataset": "A&E Attendances and Emergency Admissions, monthly, provider level",
            "licence": "Open Government Licence v3.0",
            "statistics_pages": page_urls,
            "csv_files_used": len(csv_urls),
            "retrieved_at_utc": retrieved_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "data_vintage_latest_month": latest["month"],
            "series_first_month": labels[0],
            "series_last_month": labels[-1],
            "scope": (
                "England only. Public aggregate provider counts only. "
                "No patient level data. No internal NHS data."
            ),
            "definitions": {
                "attendances": (
                    "Type 1, Type 2 and Other departments, including "
                    "booked appointments, summed over providers. The "
                    "published TOTAL row is used only for reconciliation."
                ),
                "within_4h_percent": (
                    "100 x (1 - attendances over 4 hours / attendances), "
                    "same department mix in numerator and denominator."
                ),
                "type1": "Type 1 attendances including Type 1 booked appointments.",
                "waited_12_plus_h": (
                    "Patients who waited 12 or more hours from decision "
                    "to admit to admission, as published."
                ),
            },
        },
        "latest_month": latest,
        "change_vs_previous_month": {
            "attendances": change(
                latest["attendances_all_types_incl_booked"],
                previous["attendances_all_types_incl_booked"],
            ),
            "within_4h_percent_points": round(
                latest["within_4h_percent_all_types"]
                - previous["within_4h_percent_all_types"],
                2,
            ),
            "waited_12_plus_h": change(
                latest["waited_12_plus_h_from_decision_to_admit"],
                previous["waited_12_plus_h_from_decision_to_admit"],
            ),
        },
        "change_vs_same_month_last_year": {
            "attendances": change(
                latest["attendances_all_types_incl_booked"],
                year_ago["attendances_all_types_incl_booked"],
            ),
            "within_4h_percent_points": round(
                latest["within_4h_percent_all_types"]
                - year_ago["within_4h_percent_all_types"],
                2,
            ),
            "waited_12_plus_h": change(
                latest["waited_12_plus_h_from_decision_to_admit"],
                year_ago["waited_12_plus_h_from_decision_to_admit"],
            ),
        },
        "latest_month_detail": latest_month_detail(months[-1]),
        "monthly_series": summaries,
        "forecast_evaluation": {
            "attendances": attendance_eval,
            "within_4h_percent": within_eval,
            "baselines": (
                "naive last month, seasonal naive same month last year, "
                "and trailing 12 month mean are reported beside the "
                "trend-seasonal OLS model on identical held-out months."
            ),
        },
        "next_month_forecast": {
            "attendances": next_month_forecast(labels, attendances, calendar_months),
            "within_4h_percent": next_month_forecast(
                labels, within_percent, calendar_months
            ),
        },
        "error_analysis": {
            "reconciliation_months_exact": reconciled,
            "reconciliation_months_total": len(months),
            "data_quality": quality,
            "forecast_worst_errors": {
                "attendances_trend_seasonal_ols": attendance_eval["metrics_by_method"][
                    "trend_seasonal_ols"
                ]["worst_month_by_absolute_error"],
                "within_4h_percent_trend_seasonal_ols": within_eval[
                    "metrics_by_method"
                ]["trend_seasonal_ols"]["worst_month_by_absolute_error"],
            },
            "limitations": [
                "Monthly aggregates cannot show daily or hourly pressure, case mix, or why a provider changed.",
                "Provider counts change over time as organisations merge, open or stop reporting, so provider level comparisons across the full series need care.",
                "The trend-seasonal model uses calendar month and time only. It has no weather, illness, staffing or bed capacity inputs and must not be read as an operational forecast for any single provider.",
                "Held-out evaluation covers the final 6 months only, so method rankings can change as new months publish.",
                "England only. Scotland, Wales and Northern Ireland publish separate statistics.",
            ],
        },
    }


def main() -> int:
    now = datetime.now(timezone.utc)
    results = build_results(now.date(), now)
    output_path = Path(__file__).resolve().parent / "outputs" / "results.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    latest = results["latest_month"]
    print(
        f"Wrote {output_path} | latest {latest['month']} | "
        f"attendances {latest['attendances_all_types_incl_booked']} | "
        f"within 4h {latest['within_4h_percent_all_types']}% | "
        f"12+ hour waits {latest['waited_12_plus_h_from_decision_to_admit']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
