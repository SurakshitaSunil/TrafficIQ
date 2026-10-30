# TrafficIQ — Demo Guide

This guide has two parts:

- **Setup from scratch** on a new machine: Part A.
- **Showing the project to the guide:** Parts B–E.

Every command output below is **real**. It was captured on this laptop on 29 Oct 2026, with data collection running. Your numbers will differ slightly, because new data keeps arriving.

What is safe to run while the project is live is covered separately in [`run_safety.md`](run_safety.md). In short:
- **never run** `scheduler.py` a second time, or any `finetune_*.py` / `baseline_tfidf_lr.py` script;
- **everything in this demo is read-only.**

---

## Part A — Setup from scratch

Skip this part on this laptop: it is already set up and running. Use it on a new machine, or to explain how the project is installed.

### A1. Prerequisites

| Tool | Version used | Purpose |
|---|---|---|
| Windows 11 | Home, build 26200 | Scheduler runs as a logon task; desktop alerts use Windows notifications |
| Python | 3.14.0 | Everything except the dashboard |
| Node.js / npm | 24.14.1 / 11.11.0 | Dashboard (React + Vite) |
| Git | any | Get the code |
| Google Colab (GPU) | — | Only for *training* the two models; inference runs on the laptop CPU |

### A2. Install

```powershell
git clone https://github.com/SurakshitaSunil/TrafficIQ.git
cd TrafficIQ
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium          # browser used to read Google Maps and X
cd frontend; npm install; cd ..
```

### A3. Files that are not in Git (copy them from this laptop)

Data and trained models are deliberately not committed. A fresh clone can't predict anything until these are copied in:

| Copy | Size | Why it's needed |
|---|---|---|
| `data/trafficiq.db` | ~20 MB | All collected readings and posts. Prediction needs weeks of history |
| `models/prediction/checkpoints/` | ~1 MB | Model A (`finetune_routes.pt`, `pretrain_dae_metrla.pt`) |
| `models/event_detection/checkpoints/` | ~15 MB | Model B (`finetune_gemma.pt`) and the TF-IDF classifier (`classifier.joblib`) |
| `.env` | tiny | The X session cookies (`X_AUTH_TOKEN`, `X_CT0`). Never share or commit it. Template: `.env.example` |

**Gemma's base weights.** `google/gemma-3-270m` downloads once (~540 MB) the first time Model B loads. The model is gated, so run `hf auth login` once and accept the licence on Hugging Face first.

### A4. Start the three parts

Each part runs in its own hidden process. Start them in this order:

```powershell
# 1. Data collection: runs forever, every job on its own interval
Start-Process venv\Scripts\pythonw.exe -ArgumentList "scraping\scheduler.py" -WindowStyle Hidden

# 2. Backend API (port 8000)
Start-Process venv\Scripts\python.exe -ArgumentList "-m","uvicorn","backend.main:app","--host","127.0.0.1","--port","8000" -WindowStyle Hidden -RedirectStandardOutput data\backend.out.log -RedirectStandardError data\backend.err.log

# 3. Dashboard (port 5173): keep this terminal open
cd frontend; npx vite --port 5173 --strictPort
```

Open **http://localhost:5173/**.

To make collection restart automatically at every logon (this laptop already has this, as the "TrafficIQ Scheduler" task):

```powershell
$root = (Get-Location).Path
$action = New-ScheduledTaskAction -Execute "$root\venv\Scripts\pythonw.exe" -Argument "scraping\scheduler.py" -WorkingDirectory $root
Register-ScheduledTask -TaskName "TrafficIQ Scheduler" -Action $action -Trigger (New-ScheduledTaskTrigger -AtLogOn)
```

---

## Part B — Checklist before the guide arrives (5 minutes)

1. **Is collection running?**
   - Run `python demo/show.py data`: the "newest" reading should be less than 20 minutes old.
   - The dashboard header should say **"Routes: live"**.
2. **Is X healthy?** The header should show "X: last fetch N h ago" with no "failed in a row" warning. One failure is normal (X sometimes skips an account); two in a row triggers a desktop alert.
3. **Time of day.** Demo between **08:00 and 21:00**. Model A's live forecast only exists for anchors between 07:00 and 22:00 IST. Outside that window every prediction falls back to the historical average, and the "based on current road conditions" demo won't work.
4. **Open beforehand:**
   - the dashboard in the browser (select `silk_board_to_ecity`);
   - `http://localhost:8000/docs` in a second tab;
   - a terminal in the project folder with `venv\Scripts\activate` already run;
   - the files listed in Part C as editor tabs, in order.
5. Close heavy apps. Gemma uses ~1 GB of RAM when it loads.

---

## Part C — The demo, stage by stage (~20 minutes)

The order follows the data: **collect → predict traffic (Model A) → detect events (Model B) → fuse → serve → test.**

For each stage there are three parts:
- **Show:** files to open, with the exact part to point at.
- **Run:** a command and its real output.
- **Say:** the point to make.

### Stage 1 — Data collection (`scraping/`)

**Show:**

| File | Point at |
|---|---|
| `scraping/routes_config.json` | The 15 real Bengaluru routes (origin → destination) and the poll intervals: maps every 20 min, news hourly, X every 4 h |
| `scraping/maps_scraper.py` | `DURATION_SELECTORS` (line 47): reads the travel time Google Maps displays, via a headless browser, with fallback selectors because Google renames its CSS classes |
| `scraping/scheduler.py` | `run_job` (line 107): each job is isolated, so one failing source never stops the others. `track_x_health` (line 121): X failure alerts |
| `scraping/twitter_fetcher.py` | Reads Bengaluru Traffic Police (@blrcitytraffic) and civic (GBA) accounts |

**Run:**

```text
> python demo/show.py data
ROUTE READINGS (Google Maps, every 20 min)
  59,513 readings on 15 routes over 57 days (95.3% successful)
  first 2026-09-03T18:10 UTC, newest 2026-10-29T15:10 UTC

TEXT ITEMS (news RSS feeds and X posts)
  rss        14,634
  twitter    437

MODEL B CLASSIFICATIONS (Gemma, stored by the scheduler)
  15,071 items classified, 1,403 traffic-relevant at threshold 0.5

X FETCH HEALTH: last success 2026-10-29T08:13:15+00:00, failures in a row: 1
```

```text
> Get-Content data\collection.log -Tail 12
[2026-10-29T19:58:42] connectivity restored — triggering an immediate collection cycle
[2026-10-29T19:58:42] starting job: maps_scraper
[2026-10-29T19:59:49] finished job: maps_scraper
[2026-10-29T19:59:49] starting job: rss_fetcher
[2026-10-29T20:01:05] finished job: rss_fetcher
[2026-10-29T20:01:05] starting job: classify_events
[2026-10-29T20:01:22]   event classification: 28 item(s) classified in 15s, 0 still pending
[2026-10-29T20:01:22] finished job: classify_events
[2026-10-29T20:19:23] starting job: maps_scraper
[2026-10-29T20:20:34] finished job: maps_scraper
[2026-10-29T20:39:35] starting job: maps_scraper
[2026-10-29T20:40:39] finished job: maps_scraper
```

**Say:**
- Real Indian traffic data didn't exist in a usable form. The government portals only have static statistics, and the Kaggle "Bengaluru traffic" set looked synthetic. So the project collects its own: ~60,000 readings over 8 weeks, with no API key anywhere.
- The log shows the system recovering from a network drop on its own.

### Stage 2 — Model A: traffic prediction (`models/prediction/`)

**Show:**

| File | Point at |
|---|---|
| `models/prediction/pretrain_dae.py` | The docstring (the paper's pipeline, step by step) and `class CrossConnectedDAE` (line 366): two auto-encoders whose latent spaces are linked by a mapping network (Modi et al., arXiv:2111.02115) |
| `models/prediction/finetune_routes.py` | Fine-tunes the pretrained network on our 15 routes, 20-min steps, 12 steps = 4 h ahead. **Don't run it** (it overwrites the live model) |
| `models/prediction/route_forecaster.py` | How the backend uses the model at request time |
| `models/prediction/naive_baseline.py` | The historical-average baseline every result is compared against |

**Run 1: pretraining results** (stage 1 of Model A, trained on Colab):

```text
> python demo/show.py pretrain
MODEL A, STAGE 1: pretraining on METR-LA (Los Angeles loop detectors, public), 199 target sensors
Trained on a Colab GPU for 149 min; test set 398,000 samples. Speeds in mph, 5-60 min ahead.

MAE (mph, lower is better)
                               5min    15min    30min    60min  overall
  Cross-connected DAE          2.90     3.56     4.09     4.91     4.04
  Historical average           5.41     5.39     5.35     5.26     5.34
  Persistence (no change)      2.76     3.68     4.56     5.93     4.58

MAPE (%)
                               5min    15min    30min    60min  overall
  Cross-connected DAE          8.56    10.81    12.96    15.84    12.71
  Historical average          18.47    18.39    18.21    17.87    18.17
  Persistence (no change)      7.10     9.85    12.58    16.58    12.57

Only the architecture's learned weights carry over to Bengaluru; METR-LA is never used as Indian data.
```

**Run 2: fine-tuned on Bengaluru, the main result:**

```text
> python demo/show.py model-a
MODEL A: fine-tuned cross-connected DAE, 15 routes, forecasts 20-240 min ahead
Test period 2026-10-17T17:40 -> 2026-10-25T01:20 IST (3,055 forecasts, never seen in training)

MAE (minutes, lower is better)
                              20min    60min   120min   240min  overall
  Model A (fine-tuned)         1.37     1.49     1.67     1.57     1.56
  Same model, no pretrain      1.75     1.76     1.81     1.62     1.74
  Historical average           2.67     2.60     2.41     1.92     2.34
  Persistence (no change)      0.93     1.50     2.15     3.36     2.21

RMSE (minutes)
                              20min    60min   120min   240min  overall
  Model A (fine-tuned)         2.15     2.27     2.44     2.26     2.30
  Same model, no pretrain      2.74     2.82     2.85     2.42     2.73
  Historical average           4.16     4.02     3.68     2.97     3.62
  Persistence (no change)      1.67     2.56     3.44     5.05     3.63

MAPE (%)
                              20min    60min   120min   240min  overall
  Model A (fine-tuned)         9.15    10.01    11.58    11.33    10.91
  Same model, no pretrain     12.00    12.24    13.06    11.87    12.43
  Historical average          17.78    17.59    16.67    13.34    16.06
  Persistence (no change)      6.30    10.09    15.13    27.01    16.31

Model A's error is 33% lower than the historical-average baseline (1.56 vs 2.34 min MAE).
```

**Run 3: the model reproduces its own test result.** This proves the numbers are real and the saved model is the one being served:

```text
> python models/prediction/route_forecaster.py --verify
[route_forecaster] loaded finetune_routes.pt (trained 2026-10-24T20:23:24+00:00): L=60 m=10 H=12, 129,926 parameters
  test :   3,055 samples (2026-10-17 17:40 .. 2026-10-25 01:20)
{
  "samples": 3055,
  "saved_samples": 3055,
  "horizons": {
    "20min":  { "mae": 1.3687, "saved_mae": 1.3687 },
    "60min":  { "mae": 1.4929, "saved_mae": 1.4929 },
    "120min": { "mae": 1.6682, "saved_mae": 1.6682 },
    "180min": { "mae": 1.5907, "saved_mae": 1.5907 },
    "240min": { "mae": 1.567,  "saved_mae": 1.567 }
  }
}
```

**Run 4: live forecast for all 15 routes, right now:**

```text
> python models/prediction/route_forecaster.py
[route_forecaster] loaded finetune_routes.pt (trained 2026-10-24T20:23:24+00:00): L=60 m=10 H=12, 129,926 parameters
anchor (newest 20-min bin): 2026-10-29 20:40 IST
  route                                       +20m    +60m   +120m   +180m   +240m
  biec_exhibition_corridor                    32.1    30.4    26.5    21.9    20.2
  chinnaswamy_stadium_corridor                 4.2     4.1     3.9     2.8     2.4
  freedom_park_corridor                        6.8     6.5     6.2     5.7     5.7
  ganesha_immersion_ulsoor_corridor           11.9    11.2    10.1     9.6     9.9
  hal_airport_road_corridor                   15.5    14.3    12.0     9.5     9.2
  hebbal_airport_road_corridor                33.5    33.6    32.0    29.4    29.8
  iskcon_janmashtami_corridor                  4.4     4.3     4.3     4.3     4.4
  kanteerava_stadium_corridor                  7.1     6.7     6.0     4.9     4.7
  kr_puram_banaswadi_corridor                 24.9    22.7    18.7    15.6    14.9
  nice_road_mysore_exit                       25.9    25.4    25.0    24.7    25.3
  palace_grounds_corridor                     12.8    11.9     9.8     8.5     7.6
  phoenix_mall_of_asia_corridor               13.6    12.9    11.5     9.4     9.1
  phoenix_marketcity_whitefield_corridor      24.6    22.5    20.0    17.0    16.9
  silk_board_to_ecity                         20.2    19.4    18.0    15.1    14.8
  vidhana_soudha_corridor                      9.5     8.9     7.9     7.0     6.4
```

(Minutes. At 20:40 the model correctly expects every route to empty out towards midnight.)

**Run 5: the baseline for a future date:**

```text
> python models/prediction/naive_baseline.py silk_board_to_ecity 2026-10-30 --hour 9
silk_board_to_ecity @ 2026-10-30T09:00:00+05:30 (weekday, hour 9):
  predicted speed:    36.5 km/h
  predicted duration: 17.8 min (over 10.81 km)
  bucket level used:  day_type_and_hour (n=118)
```

**Say:**
- Pretraining on public US data helps: 1.56 vs 1.74 min MAE compared with the same network trained from scratch.
- Model A beats the historical average at every horizon: 33% lower error overall.
- Persistence ("traffic stays as it is now") is better only at 20 minutes, which is expected. Model A wins from 60 minutes on.

### Stage 3 — Model B: event detection (`models/event_detection/`)

**Show:**

| File | Point at |
|---|---|
| `models/event_detection/finetune_gemma.py` | `build_model` (line 219): Gemma 3 270M with LoRA adapters, only 1.4% of the weights trained, on Colab |
| `models/event_detection/gemma_classifier.py` | CPU inference wrapper |
| `models/event_detection/classify_events.py` | The scheduler job that classifies every new post after each fetch (see "28 item(s) classified in 15s" in the log above) |
| `models/event_detection/tune_threshold.py` | Choosing the decision threshold on the validation split, not the test split |

**Run 1: test results, plus Gemma classifying three real collected posts live** (~20 s):

```text
> python demo/show.py model-b --gemma
MODEL B: is a post traffic-relevant? 870 hand-labelled posts (217 relevant), test split 131

  model                     subset      n  precision  recall     F1
  Gemma 3 270M + LoRA       all       131       0.74    0.88   0.81
                            twitter    29       0.96    1.00   0.98
                            other     102       0.36    0.56   0.43
  TF-IDF + LogReg           all       131       0.93    0.79   0.85
                            twitter    29       1.00    1.00   1.00
                            other     102       0.50    0.22   0.31

  'twitter' = traffic police / civic X posts, 'other' = news. Fusion uses TF-IDF (higher precision on news).
[fusion.classifier] loaded classifier trained on 620 rows (58 positive / 562 negative) at 2026-10-27T10:28:49.281442+00:00
approach: registered_head — transformers 5.20.2 registers Gemma3TextForSequenceClassification for model_type 'gemma3_text'
trainable params: 3,797,632 of 271,896,448 (1.40%) — LoRA adapters + head
[gemma_classifier] loaded finetune_gemma.pt (registered_head, trained 2026-10-27T19:23:02+00:00) in 11.6s

REAL COLLECTED POSTS, CLASSIFIED NOW
  @blrcitytraffic advisory (X)
    TF-IDF: RELEVANT   Gemma p=1.00
    "Traffic advisory" Due to a vehicle breakdown near Silk board junction towards 5th main road HSR layout , is h...
  r/bangalore post (RSS)
    TF-IDF: RELEVANT   Gemma p=0.92
    VIP zero traffic on airport road again. sent all of us to service road and the main road was literally empty  ...
  The Hindu article (RSS)
    TF-IDF: not relevant   Gemma p=0.00
    Should elephants be part of festivals?: Matter needs scientific review, says Madhu Bangarappa...
```

You will also see a `score.weight | MISSING` table while Gemma loads. That is expected: the classification head is filled from the TrafficIQ checkpoint immediately after.

**Run 2 (optional, ~75 s): threshold sweep on the validation split:**

```text
> python models/event_detection/tune_threshold.py
load check vs Colab: test probabilities differ by max 0.0115 (mean 0.0013); 0 of 131 decisions at 0.5 flip

VALIDATION split (n=130) — choose the threshold here
    thr  ALL  P     R     F1  (TP/flagged)  NON-X  P     R     F1  (TP/flagged)  X  P     R
   0.50   0.83  0.75  0.79 (24/29 )          0.38  0.27  0.32 ( 3/8  )            1.00  1.00
   0.60   0.89  0.75  0.81 (24/27 )          0.50  0.27  0.35 ( 3/6  )            1.00  1.00
   0.70   0.96  0.72  0.82 (23/24 )          0.67  0.18  0.29 ( 2/3  )            1.00  1.00
   0.75   1.00  0.69  0.81 (22/22 )          1.00  0.09  0.17 ( 1/1  )            1.00  1.00
   ...
TEST split (n=131) — reference only
   0.50   0.74  0.88  0.81 (29/39 )          0.36  0.56  0.43 ( 5/14 )            0.96  1.00
   0.70   0.88  0.85  0.86 (28/32 )          0.50  0.44  0.47 ( 4/8  )            1.00  1.00
  tfidf   0.93  0.79  0.85 (26/28 )          0.50  0.22  0.31 ( 2/4  )            1.00  1.00
```

**Say:**
- Gemma finds more of the relevant posts: recall 0.88 vs 0.79.
- But on news it flags too much: precision 0.36. No threshold beat TF-IDF on the validation split.
- So the **TF-IDF model drives fusion**, and **Gemma powers the "traffic-relevant" badge** in Nearby Events.
- Results are always reported for X posts and news separately, because most relevant posts are police advisories on X.

### Stage 4 — Fusion and its evaluation (`fusion/`, `evaluation/`)

**Show:**

| File | Point at |
|---|---|
| `fusion/fusion_service.py` | Lines 64–68: the measured constants (+6% for a police post in the 3 h before, +3.5% for one earlier that day) and `APPLY_EVENT_ADJUSTMENT = False` |
| `fusion/keyword_matching.py` | How a post is matched to a route (word-boundary keyword matching) |
| `evaluation/fusion_evaluation.md` | The written-up evaluation and the decision |

**Run 1: does a detected event change travel time?**

```text
> python evaluation/event_effect.py
observations 07-22h IST: 34,983 on 840 route-days (2026-09-04 .. 2026-10-29)
detected events (keyword match + TF-IDF relevant) inside that range: 194 on 155 route-days; by source: rss=157, twitter=37

DAY VIEW — mean excess travel time on route-days with a detected event within +/-W days vs without
  W=0:  155 event route-days vs  685:  +1.60%  CI95 (-0.17, 3.33)
  W=1:  330 event route-days vs  510:  +1.61%  CI95 (0.16, 3.2)
  W=3:  521 event route-days vs  319:  +0.22%  CI95 (-1.34, 1.81)

HOUR VIEW — observations within N hours after a detected event's publication vs all others
  N=1h:   358 obs on 111 route-days:  +2.14%  CI95 (-0.62, 5.06)
  N=3h:   944 obs on 117 route-days:  +2.41%  CI95 (-0.83, 4.14)
  N=6h:  1699 obs on 135 route-days:  +2.26%  CI95 (-0.64, 3.82)
```

(Trimmed: the real output also breaks each line down by number of events.)

**Run 2: end-to-end, does adding the event effect improve the forecast?**

```text
> python evaluation/fusion_eval.py
evaluation period: 2026-10-17 17:40 .. 2026-10-29 20:40 IST
samples: 4,655 forecasts x 12 horizons = 55,860 points on 195 route-days
fusion effects re-measured on pre-evaluation data (27,313 readings): recent X post +4.46% CI(-0.22, 8.47) (21 route-days), same day +4.59% CI(1.44, 8.36) (25 route-days)

=== pre-period calibrated: +4.46% within 3 h of an X post, +4.59% same day ===
  group                 points rt-days | HistAvg  +fusion            Δ CI95 | Model A  +fusion            Δ CI95
  no event              43,059     149 |   2.071    2.071        [0.0, 0.0] |   1.490    1.490        [0.0, 0.0]
  event (any source)    12,801      46 |   2.298    2.333    [-0.017, 0.09] |   1.699    1.727    [0.002, 0.064]
  event (X post)         2,985      11 |   2.122    2.275    [-0.079, 0.35] |   1.542    1.663    [0.013, 0.235]
  adjustment fired         942       8 |   3.387    3.871   [-0.248, 0.906] |   1.591    1.977    [0.074, 0.665]
```

(Trimmed: a second table repeats this with the deployed constants and gives the same picture.)

**Say:**
- Event days really are harder to predict: Model A's error is 1.70 vs 1.49 min.
- But adding a fixed percentage made forecasts **worse** where it fired: +0.39 min MAE on Model A, with a confidence interval entirely above zero.
- So, based on this evidence, fusion is **explanation-only**: detected events are named and linked in the explanation but not added to the number.
- The measured constants are kept, so the adjustment can be switched back on if more data shows it helping.
- This is an honest negative result, measured on data the models never saw.

> **Note: two sets of fusion numbers, and why they don't conflict.** `fusion_service.py` holds +6% / +3.5%; `fusion_eval.py` prints +4.46% / +4.59%. They measure the same effect on different data:
> - **+6% / +3.5%** come from `event_effect.py` over all collected weeks (825 route-days).
> - **+4.46% / +4.59%** are re-measured by `fusion_eval.py` on the weeks *before* its evaluation period only, so the evaluation doesn't test numbers fitted on its own test data. The evaluation ran both sets and they gave the same picture: no accuracy gain.
>
> With `APPLY_EVENT_ADJUSTMENT = False`, **neither set changes any prediction**: `adjustment_pct` is always 0 and the predicted and adjusted times are identical (checked live on 30 Oct: Silk Board 28 Oct 10:00 → 18.2 / 18.2 min; Hebbal–Airport 30 Oct 11:00 → 33.4 / 33.4 min). The only place +6% / +3.5% still appears is the `technical_explanation` text, quoted as the historical measurement ("travel times … ran about 6% above normal") with a note that it isn't added. The constants were deliberately left unchanged; re-tune them only if the adjustment is ever switched back on.

### Stage 5 — Backend and dashboard (`backend/`, `frontend/`)

**Show:**

| File | Point at |
|---|---|
| `backend/main.py` | The endpoints: status, routes, history, events, nearby-events, predict |
| `backend/services/prediction_service.py` | `_model_a_prediction` (line 135): use Model A inside its 4-hour window, else the historical average. `_plain_summary` (line 171): the plain-language explanation |
| `backend/services/nearby_events_service.py` | `ROUTE_VENUES` (line 62): event venues near each route (KTPO, Palace Grounds…), with a city-wide fallback so the panel is never blank |
| `frontend/src/components/RoutePrediction.jsx` | The prediction panel and the "Why this prediction" source cards |

**Run: ask the live backend from the terminal.** Three cases.

```text
> python demo/show.py predict silk_board_to_ecity 2026-10-29 22        # inside Model A's 4-hour window
silk_board_to_ecity, 2026-10-29 22:00 IST
  predicted: 19.2 min, 33.8 km/h, moderate congestion, confidence: n/a
  usual for this hour: 20.6 min
  forecast from: model_a_dae
  explanation: Traffic is about 7% lighter than usual for this time of day, based on current road conditions.
  suggestion: leave around 02:00 instead (13.8 min)

> python demo/show.py predict silk_board_to_ecity 2026-10-28 10        # a day with a police advisory
silk_board_to_ecity, 2026-10-28 10:00 IST
  predicted: 18.2 min, 35.7 km/h, moderate congestion, confidence: medium
  usual for this hour: 18.2 min
  forecast from: historical_average  (Model A not used: Model A only forecasts forward from the newest traffic data (29 Oct 20:40 IST).)
  explanation: Expect typical weekday traffic for 10:00. Traffic police reported an incident near this route shortly before this time, which may add delay.
  source: Traffic Advisory — Bengaluru Traffic Police - https://x.com/blrcitytraffic/status/2115273008311115783
  suggestion: leave around 06:00 instead (13.7 min)

> python demo/show.py predict silk_board_to_ecity 2026-10-30 18        # tomorrow, outside the window
silk_board_to_ecity, 2026-10-30 18:00 IST
  predicted: 21.3 min, 30.4 km/h, moderate congestion, confidence: n/a
  usual for this hour: 21.3 min
  forecast from: historical_average  (Model A not used: Model A only covers the 4 h after the newest traffic data (up to 30 Oct 00:40 IST).)
  explanation: Expect typical weekday traffic for 18:00. No incidents reported near this route so far.
```

For a daytime demo, use today's date and an hour 1–3 hours ahead to get the `model_a_dae` case.

Then open **http://localhost:8000/docs**. It lists every endpoint, and the guide can try `/predict` there directly.

**Dashboard click-path** (http://localhost:5173/):

1. **Header:** live collection status, and X's last fetch.
2. **Select `silk_board_to_ecity`:**
   - current reading ("Now: …");
   - history chart: observed, typical and live forecast lines; switch 24h/72h/7d;
   - map coloured by the predicted congestion.
3. **Today, 1–2 hours ahead:**
   - summary says "… based on current road conditions" (Model A);
   - the map colour matches the predicted congestion.
4. **Same day, 5+ hours ahead:** it switches to "Expect typical weekday traffic for …", because it's outside Model A's 4-hour window.
5. **28-10-2026, 10:00:**
   - "Why this prediction" names the police advisory;
   - the source card shows the full Kannada + English post. Click it to open the original on X.
6. **Nearby Events:** local happenings ("Near your route", or the city-wide list), each with Gemma's traffic-relevant badge.
7. **Type 01-01-2000 in the date field:** a clear out-of-range message instead of a prediction. This is a defect the UI tests found and that was fixed.

### Stage 6 — Testing (`tests/ui/`)

**Show:** `tests/ui/UI_TEST_CASES.md`. It has 24 test cases (positive, negative/edge, dashboard), with steps, expected and actual results, and the two defects found and fixed.

**Run:** two cases live, ~15 s. The browser is hidden; the result prints in the terminal:

```text
> python tests/ui/run_ui_tests.py P04 N01
P04  PASS    6.6s  A detected police advisory gives the right explanation and source card
      -> summary: 'Expect typical weekday traffic for 10:00. Traffic police reported an incident near this route shortly before this time, which may add delay.'; card posted 1 day ago
N01  PASS    4.1s  Date far in the past (01-01-2000)
      -> picker limits 2026-09-03 to 2026-11-28; input flagged invalid=True; notice: "No prediction for 1 Jan 2000: that's before TrafficIQ started collecting traffic data, so it's outside the range it can predict for. Pick a date from 3 Sept 2026 (when data collection began) to 28 Nov 2026."; prediction shown=False; predict requests=0

2/2 passed
```

The full suite takes about 4 minutes. Last full run: **24/24 passed**.

---

## Part D — Results to quote

| Claim | Number | Source |
|---|---|---|
| Data collected | 59,513 route readings, 15 routes, 57 days, 95.3% successful; 15,071 news/X posts | `demo/show.py data` |
| Model A vs historical average | 1.56 vs 2.34 min MAE (33% lower), test split | `demo/show.py model-a` |
| Model A vs historical average, later period | 1.49 vs 2.07 (no-event days), 1.70 vs 2.30 (event days) | `evaluation/fusion_eval.py` |
| Pretraining helps | 1.56 vs 1.74 min MAE (same network from scratch) | `demo/show.py model-a` |
| Model A MAPE | 10.9% overall (historical average 16.1%) | `demo/show.py model-a` |
| Model B (Gemma) | precision 0.74, recall 0.88, F1 0.81; on X posts 0.96 / 1.00 | `demo/show.py model-b` |
| Model B baseline (TF-IDF) | precision 0.93, recall 0.79, F1 0.85 | `demo/show.py model-b` |
| Fusion adjustment | worse where it fired: +0.39 min MAE on Model A (CI +0.07 to +0.67), so explanation-only | `evaluation/fusion_eval.py` |
| UI testing | 24/24 passed after fixing 2 defects | `tests/ui/UI_TEST_CASES.md` |

## Part E — Files you don't need to show

- `models/event_detection/export_labeling_sample*.py`, `merge_*.py`: one-off labelling helpers.
- `models/event_detection/baseline_tfidf_lr.py`: trains the TF-IDF baseline. Its results are in `show.py model-b`.
- `scraping/reddit_fetcher.py`, `scraping/btp_advisory_fetcher.py`: disabled sources, replaced by RSS and X.
- `scraping/geocode_routes.py`: one-off, produced the map lines.
- `backend/database/migrate_wal.py`: one-time database migration.
- `start_demo_*.ps1`: old launchers from early October.
- `frontend/src/theme/`, `lib/`, `api/`: styling and plumbing.

---

## Part F — Questions the guide may ask

**1. Why pretrain on Los Angeles (METR-LA) data if the project is about Bengaluru?**
Only the network's *general* knowledge carries over: daily rhythm, how congestion builds and spreads. METR-LA is never presented as Indian data. All Bengaluru predictions come from fine-tuning on our own 8 weeks of readings. The evidence that it helps: the pretrained-then-fine-tuned model has 1.56 min MAE, against 1.74 for the same network trained from scratch.

**2. Why not use the Google Maps or Twitter API?**
The project rule is no registered APIs: no keys, no billing, no developer accounts. Google Maps is read with a headless browser exactly as a user sees it, at a low rate (15 routes every 20 minutes). The cost is fragility: Google renames page elements. That's handled with fallback selectors and failure logging (95.3% of readings succeed).

**3. Isn't reading X with a logged-in account against its terms?**
Yes, and the project says so openly. X has had no logged-out access since 2023, and the traffic police publish their advisories mainly there. Mitigations:
- a throwaway account;
- a slow poll (every 4 hours);
- failures are detected automatically, with a desktop alert after 2 in a row and a one-command recovery script.

It is the only login-based source, a deliberate and documented exception.

**4. Why does the live forecast only go 4 hours ahead?**
Model A was trained to predict 12 steps of 20 minutes = 4 hours from the newest reading. Beyond that, or for another day, the app uses the historical average for that weekday and hour, and says so in the explanation. Extending to 8 hours would need retraining; that experiment is planned.

**5. "Persistence" beats Model A at 20 minutes — isn't your model worse?**
Over 20 minutes traffic barely changes, so "same as now" is very hard to beat; this is normal in traffic forecasting. Model A matches it at 60 minutes and is far better beyond (240 min: 1.57 vs 3.36). Overall it is better: 1.56 vs 2.21 MAE.

**6. Why doesn't the fusion layer change the predicted number?**
Because the evaluation showed it shouldn't. Adding the measured event effect made forecasts worse where it fired: +0.39 min MAE on Model A, with a confidence interval above zero. On the historical average the result was inconclusive, with only 8 route-days. Model A already "sees" an incident in the live readings, so a bump double-counts it. Detected events are still named and linked in the explanation.

**7. If TF-IDF beats Gemma, why use Gemma at all?**
They have different strengths:
- Gemma finds more relevant posts (recall 0.88 vs 0.79) and handles wording it hasn't seen.
- On news articles it raises too many false alarms (precision 0.36).

So the high-precision TF-IDF model drives fusion, and Gemma powers the "traffic-relevant" badge on Nearby Events, where a false alarm costs little. The threshold sweep on the validation split confirmed that no threshold made Gemma better than TF-IDF for fusion.

**8. Only 870 labelled posts — is that enough?**
It is small, which is why:
- results are reported separately for X posts and news;
- the threshold was chosen on a validation split, not the test split;
- LoRA was used, training only 1.4% of Gemma's weights to avoid overfitting.

On X posts (police advisories) both models are near-perfect; news is the hard part.

**9. How do you know there is no data leakage?**
- All splits are chronological: training data ends before the test period starts.
- `route_forecaster.py --verify` rebuilds the test set from the raw database and reproduces the saved error exactly.
- The fusion evaluation re-measured the event effect using only data from before its evaluation period.

**10. What happens if the laptop sleeps or the internet drops?**
- Sleep is disabled for collection.
- The scheduler checks connectivity and runs a catch-up collection when the network returns (visible in the log).
- It starts automatically at logon.

Known limitation: nothing restarts it if the process itself crashes (no watchdog).

**11. Why SQLite and not a "real" database?**
One machine, one writer and a 20 MB database. SQLite in WAL mode lets the scheduler write while the backend reads, with nothing to install or administer.

**12. Why OpenStreetMap instead of Google Maps for the route map?**
Google's map widget needs an API key and billing. The OSM map is free, and the line colour comes from TrafficIQ's own prediction, not a third-party traffic layer.

**13. What does the confidence badge mean?**
It rates how strongly a detected incident relates to the chosen time:
- **"Medium":** a traffic-police advisory near the route was posted within the 3 hours before.
- **"Low":** an advisory was posted earlier that same day.
- **"No events":** no police advisory. News items are still named in the explanation, but they get no rating, because they showed no measurable effect on travel time.

**14. How was the system tested?**
- Models: MAE/RMSE/MAPE against two baselines on held-out data (Model A); precision/recall/F1 on a labelled test set (Model B); an end-to-end with/without-fusion evaluation.
- Dashboard: 24 automated UI test cases run in a real browser, read-only against the live system. Two defects were found and fixed.

**15. What are the limitations, and what would you do next?**
- Only 8 weeks of data and 15 routes.
- The live forecast covers 4 hours (an 8-hour version is planned).
- Model B only decides "traffic-relevant or not". It can't yet extract the event's date or place, so an advance announcement counts on the day it was posted.
- The X access will need occasional manual recovery.
- No watchdog for the collector.

Next steps: more weeks of data (which would also let the fusion adjustment be re-tested), the 8-hour model, and training Model B to extract event type, place and date.
