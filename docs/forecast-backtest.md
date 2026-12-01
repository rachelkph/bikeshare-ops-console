# Planner forecast: method and backtest

The Planner tab warns when a station is likely to **run out of bikes or open docks in the next 30 minutes**. This page explains how the forecast works and how accurate it was when tested on months it had never seen.

## How it works

The forecast is a statistical **change profile**, not machine learning.

1. **Learn each station's usual pattern.** From 11 months of history (2025-06-01 to 2026-04-30), sampled every 5 minutes, it records how far each station's bikes, and separately its open docks, usually drop over the next 30 minutes. It keeps one record per station, per day type (weekday or weekend) and per 15-minute time of day in New York time.
   - The result is a table of chances such as "P(this station loses at least 3 bikes in the next 30 min, weekdays around 5:30 pm)."
   - Moments when the station was already empty, or not in service, are left out.
   - Combinations with fewer than 20 observations are dropped.
2. **Every 5 minutes, look up the current count.** A station with 3 bikes runs out if it loses at least 3. The chance of that comes straight from the table.
3. **Warn if the chance is 30% or higher.** Warnings are ranked by chance, riskiest first. Each warning gets:
   - a rough time, shown only when the station is usually losing bikes fast enough to run out sooner than 30 minutes: the current count divided by the usual 30-minute loss, rounded to 5 minutes;
   - a plain-English reason built from the same chance, e.g. "1 bike left. On weekdays around 1:00 pm, this station loses 1 or more bikes within 30 min 58% of the time."

A station that is already empty or full doesn't get a forecast. It's already on the Operator tab.

## What counts as right and wrong

- **Run out:** the station hits 0 bikes (or 0 open docks) at **any** 5-minute check during the 30 minutes after the warning, not just at the end.
- **Hit rate:** the share of warnings where the station really did run out.
- **Miss rate:** the share of real run-outs that had **no** warning in the 30 minutes before. A forecast can look accurate just by rarely warning; the miss rate catches that, so it is always shown next to the hit rate.
- **Unscored:** windows that can't be judged because of missing data. They are counted and shown, never dropped.

## Data and windows

| Use | Window (NY local) | Why |
|---|---|---|
| Build the profile | 2025-06-01 → 2026-04-30 | Most recent 11 months before the held-out data. The 2023–2024 files aren't used, because stations and patterns change. |
| Pick the threshold | 2026-05-01 → 2026-05-31 | Chosen here only. This window was never used to build the profile. |
| Final test | 2026-06-01 → 2026-09-27 | Never used for building or tuning. The history ends 2026-09-27. |

Source: public GBFS station-status history (Kaggle "Citi Bike Stations"), about every 2 minutes, reduced to the last reading in each 5-minute slot.
- The profile covers 444,077 station/day-type/time-slot rows for 2,316 stations.
- 62 stations in the history couldn't be matched to today's station IDs and were left out of the profile.
- 25 unmatched stations were left out of the test.

## Choosing the threshold (May 2026 only)

| Threshold | Hit rate | Miss rate | Warnings |
|---|---|---|---|
| **0.3** | **44.9%** | **21.2%** | 1,093,262 |
| 0.4 | 50.8% | 31.9% | 724,332 |
| 0.5 | 56.2% | 44.8% | 459,773 |
| 0.6 | 61.7% | 60.7% | 258,797 |
| 0.7 | 68.2% | 79.1% | 107,533 |

The rule fixed before testing: pick the threshold with the best hit rate minus miss rate (ties go to the higher threshold). That gave **0.3**. Raising the threshold makes warnings more accurate but misses many more run-outs.

## Results on the test months (June–September 2026)

| Measure | Result |
|---|---|
| Hit rate (warnings that came true) | **46.6%** (1,994,236 of 4,279,637 checked) |
| Miss rate (run-outs with no warning) | **25.8%** (261,199 of 1,012,378 run-outs) |
| Unscored warnings / run-outs | 830 / 0 |
| Warnings per day | about 36,000 (about 125 at any 5-minute check) |

In plain words: about **3 of every 4 run-outs got a warning first**, and **just under half of all warnings came true** within 30 minutes. Many "run-outs" are short: a station touches 0 and recovers minutes later. That is part of why both numbers look the way they do. Each 5-minute check counts as a separate warning, so a station flagged for an hour counts 12 times.

### Compared with a simple rule

Is the profile better than just "warn when a station has k or fewer bikes (or open docks) left"? The rule was given the same chance to tune: k was picked from 1–3 on May with the same objective, then scored on the same test months.

| Method | Hit rate | Miss rate | Hit − miss | Warnings |
|---|---|---|---|---|
| Change profile (shipped) | 46.6% | 25.8% | 0.208 | 4.28 million |
| Simple rule, k = 2 | 20.1% | 3.3% | 0.168 | 16.4 million |

The simple rule catches almost every run-out, because nearly every run-out starts from 1–2 bikes. But it warns almost **4 times as often**, and only about 1 in 5 of its warnings comes true. The profile warns at about a quarter of the rule's volume and more than doubles its hit rate, at the cost of missing about a quarter of run-outs. On the agreed measure (hit − miss) the profile is ahead by 0.04, a modest margin. Most of its value is in telling which low stations will actually run out.

### Does "N% chance" mean N%?

Hit rate on the test months, grouped by the chance the forecast gave:

| Chance shown | Warnings | Came true |
|---|---|---|
| 30–40% | 1,444,111 | 35.8% |
| 40–50% | 1,034,845 | 43.6% |
| 50–60% | 781,985 | 50.6% |
| 60–70% | 585,258 | 57.5% |
| 70–80% | 311,664 | 65.5% |
| 80–90% | 102,537 | 72.9% |
| 90–100% | 19,237 | 79.9% |

Higher chances do come true more often, and the middle range is close to what the page says. Above about 60%, the forecast is **overconfident** by 5–15 points (a "90%+" warning came true 80% of the time), so the Planner's percentages should be read as a ranking more than an exact probability.

## Was a machine-learning model better?

The plan set a bar before testing: if fewer than half of the warnings came true, try one free gradient-boosting model, and switch only if it beat the profile by at least 10 points on hit rate minus miss rate. The profile came in at 46.6%, so the model was tried. It used scikit-learn's HistGradientBoostingClassifier with these inputs: the current count, the profile's chance, the last 15 and 30 minutes' change, the time slot, e-bikes, and the station's base rate. It was trained on a 1.2% sample of the same training months, with its threshold picked on May and scored on the same test months.

| Method | Hit rate | Miss rate | Hit − miss |
|---|---|---|---|
| Change profile (shipped) | 46.6% | 25.8% | 0.208 |
| Gradient boosting | 50.2% | 24.0% | 0.263 |

The model was better by **0.055** (5.5 points on hit − miss), below the 10-point bar set before testing, so the simpler profile ships. Almost all of the model's skill came from the profile's own chance and the current count. Recent momentum added very little.

## Limitations

- **Season:** the profile comes from June 2025 to April 2026. Holidays, weather and events aren't modelled.
- **Threshold grid:** the threshold choices were 0.3–0.7, and 0.3 was the lowest. A lower one might cut misses further, but it would add even more warnings.
- **Live scoring differs slightly from the backtest:**
  - Live, a warning is checked if at least 5 of the 6 polls in its window succeeded; the backtest needs all 6.
  - Live, a station counts as stale based on its latest report time.
  - Scoring each test month reads the previous 6 hours (for the previous value and earlier warnings), as the live site does.
- **Live track record:** the Planner shows these backtest numbers, labelled "Tested on past data (Jun–Sep 2026)", until 7 days of live warnings have been checked. After that it shows live results.

## Rebuilding

On a Mac with the history files in `data/backfill/` (gitignored):

```bash
uv run --group forecast python scripts/forecast/build_profile.py --data data/backfill \
  --start 2025-06-01 --end 2026-05-01 --out data/forecast/profile.csv          # ~4 min, ~5 GB RAM
uv run --group forecast python scripts/forecast/backtest.py --data data/backfill \
  --profile data/forecast/profile.csv --select 2026-05-01..2026-06-01 \
  --test 2026-06-01..2026-09-28 --out data/forecast/backtest.json              # ~2 min
```

Then load both files on the server with `forecast-load` (see `docs/deploy.md`, Step 15). A reload replaces every profile row, so reclaim the old rows' space afterwards:

```bash
sudo -u postgres psql -d opsconsole -c 'VACUUM (ANALYZE) forecast_profile'
```

Nightly backups leave out `forecast_profile`'s rows (they can always be rebuilt here), so keep `profile.csv` and `backtest.json` on the Mac. After restoring a backup, run `forecast-load` again.
