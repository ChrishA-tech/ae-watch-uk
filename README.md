# AE-Watch UK

Live public NHS England A&E statistics, analysed end to end: a
continuous monthly series, provider and regional detail for the latest
month, and a held-out forecast evaluation with baselines reported
beside the model.

Every number in this project comes from published aggregate counts.
There is no patient level data, no internal NHS data, and no
substitute data path: if a fetch or validation step fails, the run
stops with a named `LiveDataError` and writes nothing.

## Live data source

- Publisher: NHS England, A&E Attendances and Emergency Admissions,
  monthly, provider level. Open Government Licence v3.0.
- Statistics pages:
  - https://www.england.nhs.uk/statistics/statistical-work-areas/ae-waiting-times-and-activity/ae-attendances-and-emergency-admissions-2026-27/
  - https://www.england.nhs.uk/statistics/statistical-work-areas/ae-waiting-times-and-activity/ae-attendances-and-emergency-admissions-2025-26/
  - https://www.england.nhs.uk/statistics/statistical-work-areas/ae-waiting-times-and-activity/ae-attendances-and-emergency-admissions-2024-25/
- `ae_watch.py` discovers the monthly CSV links from those official
  pages at run time through the site WordPress JSON API, so new months
  are picked up without code changes. Each monthly file URL used is
  recorded in `outputs/results.json`.
- Latest live run: retrieved 2026-12-28T10:51:49Z, 32 monthly files,
  April 2024 to November 2026. Data vintage: November 2026 is the
  latest published month.
- Scope: England only. Scotland, Wales and Northern Ireland publish
  separate statistics.

Definitions used throughout: attendances are Type 1, Type 2 and Other
departments including booked appointments, summed over providers. The
published TOTAL row is used only for reconciliation, never added to
provider rows. Within-4-hours percent is
100 x (1 - attendances over 4 hours / attendances) with the same
department mix in numerator and denominator. Type 1 figures include
Type 1 booked appointments.

## Latest month: November 2026

| Measure | November 2026 | vs October 2026 | vs November 2025 |
| --- | ---: | ---: | ---: |
| Attendances, all types | 2,470,936 | -30,063 (-1.2%) | +123,890 (+5.28%) |
| Within 4 hours, all types | 73.0% | -0.97 points | -1.22 points |
| Within 4 hours, Type 1 | 59.07% | - | - |
| Waited 4 to 12 hours from decision to admit | 82,064 | - | - |
| Waited 12+ hours from decision to admit | 62,535 | +4,695 (+8.12%) | +11,887 (+23.47%) |
| Emergency admissions, total | 545,583 | - | - |
| Providers reporting | 191 | - | - |

Attendances over the 12 months to November 2026 total 28,687,723.

Regional within-4-hours percent, all types, November 2026: London
75.54%, North East and Yorkshire 74.42%, South East 74.08%, East of
England 71.82%, Midlands 71.57%, North West 71.56%, South West
69.99%.

Across the 117 providers with at least 5,000 Type 1 attendances in
November 2026, the median Type 1 within-4-hours percent was 58.21%
and none reached 95%. The lowest was North Tees and Hartlepool NHS
Foundation Trust at 36.09% (5,550 Type 1 attendances) and the highest
was Sheffield Children's NHS Foundation Trust at 86.08% (5,652 Type 1
attendances). Full lowest and highest five lists, with 12+ hour waits,
are in `outputs/results.json`. Provider comparisons need care: case
mix, department type and local counting practice differ, and monthly
aggregates cannot explain why a provider sits where it does.

Liverpool providers, November 2026: Liverpool University Hospitals
NHS Foundation Trust reported 28,343 attendances, 66.04% within 4
hours across all types, and 1,270 waits of 12+ hours from decision to
admit. Liverpool Women's NHS Foundation Trust reported 1,659
attendances and 88.79% within 4 hours. Liverpool Heart and Chest
Hospital NHS Foundation Trust reported zero attendances in this
collection that month, so no percent is shown for it.

## Forecast evaluation, held out

Rolling one-step-ahead evaluation on the final 6 months, June 2026 to
November 2026, refitting each month on earlier data only. Baselines
are reported beside the trend-seasonal OLS model (intercept, linear
trend, calendar month indicators) on identical held-out months.

Attendances, mean absolute error: trend-seasonal OLS 47,699 (MAPE
1.95%), naive last month 66,547 (2.75%), trailing 12 month mean
91,737 (3.71%), seasonal naive same month last year 100,047 (4.08%).
The model beat every baseline on attendances. Its worst held-out
month was September 2026, under-predicting by 93,567 attendances.

Within-4-hours percent, mean absolute error in percentage points:
naive last month 0.56, trailing 12 month mean 0.63, seasonal naive
0.75, trend-seasonal OLS 1.35. Here the model was the worst method
tested and the naive baseline was best, so the honest reading is that
last month's percent is hard to beat one month ahead with calendar
information alone. The model's worst held-out month was August 2026,
over-predicting by 2.16 points.

December 2026 forecasts, labelled as forecasts and not observed data,
are in `outputs/results.json` for every method: attendances range
from 2,326,139 (seasonal naive) to 2,470,936 (naive), with the model
at 2,439,632. Within-4-hours percent ranges from 73.0% (naive) to
74.74% (trailing mean), with the model at 73.13%.

## Error analysis

- Reconciliation: provider rows summed exactly to the published TOTAL
  row in all 32 months, across all 18 numeric columns, with maximum
  absolute difference 0. England totals in this project are provider
  sums, and that check is what makes them trustworthy.
- Schema: one file, September 2024, carries trailing extra columns
  (blank headers and a column named "a"). Extra columns are recorded
  in the output and ignored; missing required columns, non-integer or
  negative values, duplicate org codes, multiple periods in one file,
  a missing or repeated TOTAL row, and gaps in the monthly series all
  stop the run with a named error.
- Plausibility: in no provider-month-type cell did attendances over 4
  hours exceed attendances (0 cases across 32 months).
- Provider churn: monthly provider counts range from 190 to 201. 17
  org codes present in April 2024 are absent in November 2026 and 11
  codes in November 2026 were absent in April 2024, reflecting
  mergers, openings and reporting changes. Provider level comparison
  across the full series must allow for that.
- Zero reporting: 9 of 191 providers reported zero attendances in
  November 2026. They stay in provider counts, contribute zero to
  England totals, and get no percent.
- Forecast failures are listed per method and per held-out month in
  `outputs/results.json`, including the worst month for each method.

## Limits

Monthly aggregates cannot show daily or hourly pressure, case mix, or
why a provider changed. The trend-seasonal model uses calendar month
and time only, with no weather, illness, staffing or bed capacity
inputs, and must not be read as an operational forecast for any single
provider. Held-out evaluation covers 6 months, so method rankings can
change as new months publish. England only.

## Run it

```bash
python3 ae_watch.py
python3 -m unittest discover -s tests -v
```

Standard library only, Python 3.11 or newer. The live run fetches 32
monthly CSV files and takes under a minute. Tests use tiny test-only
fixtures of the published file shapes and mock only the HTTP
transport boundary; project data is live.
