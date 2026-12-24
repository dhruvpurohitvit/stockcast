# Stockcast

**Turns messy sales files into a forecast and an order amount.**

## The problem

A distributor has to commit stock months ahead. Too much ties up cash. Too little loses sales.

The history needed to decide is scattered: orders in a CSV, branch totals in Excel, an export from an old system, typed notes, a photo of a printed page. Dates are written three ways, cities are spelled four ways, and some rows are wrong.

## The solution

Drop the files in. Stockcast keeps the originals, works out what each column means, cleans and joins everything, tests several forecasting models on your own past, and tells you how much to order for each market.

![Files added with their columns recognised](docs/upload.png)

## What it achieves

| Test | Result |
|---|---|
| **Messy files:** 5 formats, one known answer | All 1,008 monthly totals exactly right, and all 4 bad rows caught |
| **Failing API:** 64,532 true values, 1 request in 12 fails | Every value recovered, with 1,278 corrections applied and 189 broken rows set aside |
| **Forecast:** 148 retail markets, 4 unseen years | **36% less error** than the same month last year (95% range: 30% to 42%), better in 126 of 148 |
| **Stock cost:** same test | **13% to 21% lower**, depending on how costly a shortage is |

The messy files are made up so that the right answer is known. The retail figures are real.

![The pipeline running, with its log](docs/pipeline.png)

## Run it

```bash
pip install -e ".[dev]"
stockcast serve        # http://localhost:8000
```

Reading photos also needs [Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html). With Docker, everything is included:

```bash
docker build -t stockcast . && docker run -p 127.0.0.1:8000:8000 stockcast
```

`site/index.html` also opens without a server and replays recorded runs. The app has no login, so keep it on your own computer.

## How it works

```
Files (CSV, Excel, text, JSON, PDF, photo) ─┐
Record API that fails ──────────────────────┼─> Bronze ─> Silver ─> Gold ─> Models ─> Order planner
NYC 311 open data ──────────────────────────┘             │
                                                          └─> Quarantine, with file and row number
```

| Question | Answer |
|---|---|
| What if a request fails? | It is retried up to 5 times with growing random waits. `Retry-After` is obeyed |
| What if it keeps failing? | The run stops, later steps are skipped, and the last good forecast stays in place |
| What if the run crashes halfway? | Finished pages are safe, and the next run continues from there |
| What if a file is added twice? | It is recognised by its content and counted once |
| What if a late file changes an old month? | Only that month is updated |
| What if a scan is hard to read? | Unclear numbers are rejected, not guessed |
| Are the queries fixed? | No. The Explore tab builds SQL from your choices, and user text never enters the SQL |
| How is a new source added? | One class with one method. Nothing after it changes |

The reasons behind each choice, and what each one costs, are in [docs/DESIGN.md](docs/DESIGN.md).

## Forecast results

Real retail sales. Average over four 12-month forecasts, for 2015 to 2018. Lower is better.

| Model | MASE | WAPE | Bias |
|---|---|---|---|
| **Average of ETS and LightGBM (chosen)** | **0.963** | **2.89%** | 0.05% |
| LightGBM, one model for all markets | 1.001 | 3.04% | 0.70% |
| ETS, one model per market | 1.043 | 3.12% | -0.60% |
| Same month last year | 1.271 | 4.54% | -3.34% |
| Same month last year, scaled by growth | 1.341 | 3.81% | 0.82% |

**How to read the 36%.** It compares 2.89% with 4.54%, the error of repeating last year. Sales grow most years, so that is an easy target. Against last year scaled by growth, a harder one, the forecast still has 24% less error.

WAPE is total error divided by total sales. MASE divides each error by that market's usual yearly change, so small markets count too.

**It does not always win.** On the medicine data, the forecast had 17.5% less error, but when a shortage costs 9 times more than extra stock, its orders cost 7.8% more than orders based on last year. That dataset has only one test year.

![Monthly sales by year, with the forecast in front](docs/forecast.png)

## Data

| Dataset | Real? | Source |
|---|---|---|
| Retail sales | Real figures, 1982 to 2018. The API that serves them is simulated and fails on purpose | Australian Bureau of Statistics, catalogue 8501.0 |
| Medicine demand | Real, 1991 to 2008 | Medicare Australia prescription counts |
| Messy files | Made up, by `tools/make_messy_sample.py` | None |
| NYC 311 | Real and live | [NYC Open Data](https://data.cityofnewyork.us/Social-Services/311-Service-Requests-from-2010-to-Present/erm2-nwe9) |

The two Australian sets come from the [tsibbledata](https://github.com/tidyverts/tsibbledata) package.

## Limits

- It needs at least 6 full years of monthly history: 4 to learn from, 1 to choose a model and 1 to test it.
- It plans by month. Daily orders are added up.
- Photos must show a clear printed table. Handwriting is not supported.
- The costs of being short or over are your estimates, and the plan is only as good as they are.
- Prices, promotions and moving holidays are not included.
- The NYC source is tested against sample responses. It has not yet been run against the live site.

## Tests

`pytest -q` runs 74 tests in under a minute. They cover the messy files, crashes, outages, repeated runs, bad uploads, SQL injection and data leaking from the future into the forecast.
