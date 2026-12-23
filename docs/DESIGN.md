# Design choices

Each choice lists what it buys and what it costs.

## Files

| Choice | Why | Cost |
|---|---|---|
| Originals are stored before anything is read | A mistake in the cleaning can be fixed and run again | Disk space |
| File names start with a hash of the content | The same file sent twice is counted once | The whole file has to be read to name it |
| Every cell is read as text | Guessing types would turn the code 007 into 7 | Numbers and dates are parsed later |
| The whole column decides the date order | One value like 25/04 settles every 03/04 in the file | If nothing settles it, day first is assumed |
| Unclear numbers in a scan are rejected | A wrong figure is worse than a missing one | Someone has to check the quarantine |
| All files are read on every run | A month can be spread over several files, so it is only right when all are added up | Slower with many large files |

## Sources and loading

| Choice | Why | Cost |
|---|---|---|
| Every source is one class with one method, `pages` | Adding a source changes nothing after it | All sources must fit one row shape |
| Page by last id seen, not by row number | Rows cannot be skipped or repeated if the source changes between requests, and late pages are as fast as early ones | The source needs an increasing id |
| A generator that yields one page at a time | Memory holds one page and not the full history | The data can only be read once per pass |
| Random waits that grow after each failure | Many clients do not all retry at the same moment | A retry may wait longer than needed |
| Only 429 and 5xx errors, lost connections and cut-off replies are retried | A bad request fails the same way every time | None |
| Page and bookmark saved in one transaction | After a crash, the next run continues from the last full page | One commit per page |
| NYC counts are made by the city's own server | One request returns a few thousand totals and not millions of complaints | Single complaints are not kept |

## Storing

| Choice | Why | Cost |
|---|---|---|
| Bronze keeps the raw text | A new or broken field cannot stop the load, and there is always evidence to check | Takes more disk, and is parsed again in silver |
| Silver key is market plus month | The database itself prevents duplicates | Slightly slower inserts |
| Highest record id wins | An old copy that arrives late cannot undo a correction | Relies on the source's id order |
| Star schema in gold | Loaded into pandas, the retail fact table takes 0.9 MB, against 14.8 MB for silver | Reading names needs a join |
| Gold is rebuilt in full | Simple, always consistent, and takes 0.04 seconds here | Would need to become incremental at a much larger size |
| One DuckDB file per dataset | SQL and column storage with no server, and one dataset cannot block another | One writer at a time. For many writers or terabytes, use Spark and Delta Lake |

## Running

- **Tasks form a graph.** `graphlib` from the standard library sorts them and rejects loops. Five tasks do not justify an Airflow server.
- **Only outages are retried.** A failed data check stops the run and skips later steps, because the same data would fail again.
- **One run at a time.** Runs share a single worker thread, and pressing the button twice returns the run that is already going.
- **The log is the real one.** Each step reports events as it works. The page asks for events after the last one it has, so nothing is downloaded twice.
- **Models are only tested again when data has changed.**

## Questions

The Explore tab turns choices into SQL. Column names come from a fixed list. Everything a user types is passed as a parameter, never pasted into the query.

## Forecasting

- **Split by time.** For retail, forecasts made from 2011 to 2013 chose the model and set the error ranges. Forecasts made from 2014 to 2017 were used only for the results. For other data, the last year is the test and up to three years before it choose the model.
- **Each dataset picks its own model.** The average of two models won on retail, and LightGBM alone won on medicine.
- **Gaps and zeros end a market's history.** A model would read them as a crash in demand.
- **LightGBM predicts growth, not sales.** Trees cannot predict above the highest value they were trained on, and sales keep rising.
- **One shared model plus one model per market.** The shared model learns common patterns. The separate models fit each market's own shape. Averaging them gave the lowest error on the validation years.
- **The 95% range resamples whole markets.** Months within a market are related, so resampling single months would look too certain. Markets are also related to each other, so the true range may be wider.

### Tried and left out

Weekday counts and Easter timing were added as LightGBM features. On the validation years the averaged model improved only from 4.16% to 4.14% WAPE, and LightGBM alone got worse, from 4.45% to 4.58%. That did not justify the extra code.

## Planning

The cheapest order is the level that demand stays under with probability `short / (short + over)`. This is the newsvendor rule. The level is read from the model's own past errors, with no assumption that they follow a bell curve.

The baseline uses the same rule with its own past errors. This makes the comparison harder to win: forecast error falls by 36%, but cost falls by 13% to 21%, because the rule already corrects part of the baseline's bias.

## Page

- The number of bronze sheets equals the number of pages loaded, up to 66. Each moving dot is an event from the run, and a failed request turns back.
- The step panels follow one real value through every layer.
- Repeated shapes use instancing, so all the monthly bars are drawn in one call.
- It draws only when something changes. Without WebGL, it falls back to 2D.
