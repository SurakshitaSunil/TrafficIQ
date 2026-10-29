# TrafficIQ — What Is Safe to Run While the Project Is Live

TrafficIQ collects data around the clock. The **scheduler** (`scraping/scheduler.py`, started at logon by the "TrafficIQ Scheduler" Windows task) and the **backend** (port 8000) must keep running. This page sorts every script by whether it can be run during a demo without disturbing them.

Run every command from the project folder with the venv active:

```powershell
cd "C:\Users\Surakshita\Desktop\MCA PROJECT\First_Setup"
venv\Scripts\activate
```

Times below were measured on this laptop on 29 Oct 2026, with collection running.

## Green — safe at any time (read-only)

These only read the database and the saved models. Run them as often as you like.

| Command | What it shows | Time |
|---|---|---|
| `python demo/show.py data` | How much data has been collected: readings, routes, days, news/X items, X health | 1 s |
| `python demo/show.py pretrain` | Model A stage 1: the real METR-LA pretraining results (Colab, 149 min) vs baselines | 1 s |
| `python demo/show.py model-a` | Model A test results (MAE/RMSE/MAPE) vs no-pretraining, historical average and persistence | 1 s |
| `python demo/show.py model-b` | Model B test precision/recall, Gemma vs TF-IDF, and TF-IDF classifying 3 real collected posts | 3 s |
| `python demo/show.py model-b --gemma` | Same, plus Gemma loaded live and classifying the 3 posts | 20–25 s |
| `python demo/show.py predict silk_board_to_ecity 2026-10-28 10` | The live backend's prediction and explanation for any route/date/hour | 1 s |
| `python models/prediction/route_forecaster.py` | Model A's live forecast for all 15 routes, +20 to +240 min | 5 s |
| `python models/prediction/route_forecaster.py --verify` | Re-runs Model A on its test set; MAE matches the saved value exactly | 6 s |
| `python models/prediction/naive_baseline.py silk_board_to_ecity 2026-10-30 --hour 9` | The historical-average baseline for one route and time | <1 s |
| `python evaluation/event_effect.py` | How much detected events change travel time (the evidence behind fusion) | 11 s |
| `python evaluation/fusion_eval.py` | End-to-end evaluation: with vs without the fusion adjustment | 17 s |
| `python tests/ui/run_ui_tests.py` | The 24 UI tests in a hidden browser (run 08:00–21:00 IST) | ~4 min |
| Browser: `http://localhost:5173/` | The dashboard | — |
| Browser: `http://localhost:8000/docs` | Interactive API documentation (FastAPI) | — |

Notes:
- `fusion_eval.py` and `event_effect.py` also accept `--json <file>`. Only give it a path outside the repo (e.g. your Desktop), so no stray output gets committed.
- The `[transformers] … score.weight | MISSING` message when Gemma loads is expected and harmless. The classification head is loaded from the TrafficIQ checkpoint right after.

## Yellow — safe, but writes something small

| Command | What it writes | Time |
|---|---|---|
| `python scraping/x_status.py` | Nothing in the project, but it pops a **test Windows notification** ("TrafficIQ: test notification") after printing X's health | 2 s |
| `python models/event_detection/tune_threshold.py` | Re-runs Gemma over the validation/test split and rewrites `finetune_gemma.thresholds.json` with the same numbers (checked: the file came out identical). Read-only for the database and the live model. Uses ~1.8 GB RAM | ~75 s |
| `python models/prediction/pretrain_dae.py --out "$env:TEMP\smoke.pt"` | A tiny CPU smoke run of the METR-LA pretraining. It writes **only to the `--out` path you give it**; never run it without `--out` (see Red). It shows the training pipeline working phase by phase, but with only 6 sensors and 60 samples its accuracy is poor (10.6 mph MAE vs the real run's 4.0). For the guide, show the real Colab results with `python demo/show.py pretrain` instead | ~35 s |
| `python scraping/rss_fetcher.py` | Adds new news items to the live database (duplicates are skipped), exactly as the scheduler does hourly. Fine to show, but they stay unclassified until the scheduler's next run | ~1 min |
| `python scraping/maps_scraper.py --route silk_board_to_ecity` | Opens Google Maps headless and stores **one extra real reading** for that route. Harmless, but prefer showing `data/collection.log` instead | ~1 min |

## Red — do NOT run while the project is live

| Command | Why not |
|---|---|
| `python scraping/scheduler.py` | Starts a **second collector**: every route gets scraped twice and X gets polled twice. One is already running (check with Task Manager → `pythonw.exe`) |
| `python models/prediction/finetune_routes.py` | **Overwrites `finetune_routes.pt`**, the Model A the backend serves, plus its metrics file. Also takes hours on CPU. Show the saved results with `demo/show.py model-a` instead |
| `python models/event_detection/finetune_gemma.py` | **Overwrites `finetune_gemma.pt`** (Model B). Trained on a Colab GPU; on this CPU it would run for hours |
| `python models/event_detection/baseline_tfidf_lr.py` | **Overwrites `classifier.joblib`**, the TF-IDF classifier fusion uses for every prediction. Its saved test metrics are in `demo/show.py model-b` |
| `python models/prediction/pretrain_dae.py` (no `--out`) | **Overwrites `pretrain_dae_metrla.pt`**, the full METR-LA pretrained model, with a tiny smoke-test model |
| `python models/event_detection/classify_events.py` | The scheduler runs it after every news/X fetch. A manual run can overlap with it and both write the same table |
| `python scraping/twitter_fetcher.py` | An extra login-based hit on the X account outside the slow schedule raises the risk of X locking the account |
| `python scraping/refresh_x_session.py` | Only for after X has logged the account out. It rewrites the cookies in `.env` |
| `python scraping/geocode_routes.py` | Rewrites the route map lines and calls public geocoding servers. Only needed when a route is added or changed |
| `export_labeling_sample*.py`, `merge_*.py` | Rebuild the hand-labelled training CSVs (and `--force` overwrites them) |
| `backend/database/migrate_wal.py` | One-time database migration, already done |
| `start_demo_backend.ps1`, `start_demo_frontend.ps1` | Old (4 Oct) demo launchers: they serve a **stale demo database** and clash with the live backend on port 8000 |
| `reddit_fetcher.py`, `btp_advisory_fetcher.py` | Disabled: Reddit blocks anonymous access and the BTP site times out (their content now arrives via RSS and X) |

## If something stops

**Backend not responding** (dashboard header says "Backend unreachable"). Restarting it doesn't affect collection:

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | ? { $_.CommandLine -like '*uvicorn*' } | % { Stop-Process -Id $_.ProcessId }
Start-Process venv\Scripts\python.exe -ArgumentList "-m","uvicorn","backend.main:app","--host","127.0.0.1","--port","8000" -WindowStyle Hidden -RedirectStandardOutput data\backend.out.log -RedirectStandardError data\backend.err.log
```

**Dashboard not loading** (`localhost:5173` refuses). In a separate terminal:

```powershell
cd frontend; npx vite --port 5173 --strictPort
```

**Scheduler stopped** (header says "Routes: stale"). Restart it the same way logon does. Check first that it really isn't running (no `pythonw.exe … scheduler.py` in Task Manager → Details):

```powershell
Start-ScheduledTask -TaskName "TrafficIQ Scheduler"
```

**X failing** (header shows "N failed in a row — refresh session"):
1. Log into the X account in a browser and clear any challenge.
2. Run `python scraping/refresh_x_session.py`.

A desktop alert fires automatically after 2 failed runs in a row.
