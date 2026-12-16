# TrafficIQ

**Event-aware travel-time forecasting for Bengaluru routes.** TrafficIQ collects live Google Maps travel times and city news / traffic-police posts around the clock, forecasts the travel time of a route for a chosen date and hour, and explains the forecast with real events detected by a fine-tuned small language model (festivals, roadworks, rallies, accidents).

**Author:** Surakshita Sunil (PES1PG25CA230) — MCA Capstone, PES University. Guide: Mr. Surendra Kumar.

## Highlights

| | |
|---|---|
| **Own dataset, collected live** | 110,000+ Google Maps readings on 15 Bengaluru routes every 20 minutes since Sep 2026, plus 28,000+ news and X posts — no paid or registered APIs |
| **Model A — travel-time forecaster** | Denoising-autoencoder network pretrained on the public METR-LA dataset (A100 GPU, Colab), fine-tuned on the Bengaluru data. **MAE 1.56 min vs 2.34 for the historical-average baseline (33% lower)**; MAPE 10.9% vs 16.1% |
| **Model B — event detector** | Gemma 3 270M fine-tuned with LoRA to flag traffic-relevant posts: precision 0.74 / recall 0.88 / F1 0.81 overall, 0.96 / 1.00 on traffic-police posts; TF-IDF + logistic regression kept as the baseline |
| **Evidence-driven fusion** | Measured the effect of detected events on travel time; adding it to the forecast made errors *worse* (+0.39 min MAE, CI +0.07 to +0.67), so events are shown as explanations rather than added to the number |
| **Full stack** | FastAPI backend, React + Chart.js dashboard with an OpenStreetMap route view, 24 automated Playwright UI tests |

## How it works

```
Google Maps (Playwright) ─┐
RSS news feeds ───────────┼─► scheduler.py ─► SQLite ─┬─► Model A: forecast travel time ─┐
X / traffic-police posts ─┘   (runs 24/7)             └─► Model B: detect events ────────┼─► fusion ─► FastAPI ─► React dashboard
                                                                                          (explanation + sources)
```

1. **Collection** (`scraping/`) — `scheduler.py` runs continuously: Google Maps every 20 min, RSS every hour, X every 4 hours. Each collector is isolated so one failure never stops the loop; it catches up automatically after network drops and raises a desktop alert if the X session expires.
2. **Model A** (`models/prediction/`) — `pretrain_dae.py` pretrains on METR-LA only to learn general traffic rhythm (it is never treated as Indian data); `finetune_routes.py` fine-tunes on the collected routes and forecasts 20–240 min ahead. `naive_baseline.py` is the historical-average baseline used for evaluation and as the fallback for dates Model A can't cover.
3. **Model B** (`models/event_detection/`) — `finetune_gemma.py` (LoRA on Colab), `classify_events.py` classifies every new post in the background after each fetch, so the API never runs the model per request.
4. **Fusion** (`fusion/`) — matches detected events to routes by road and venue keywords and writes a plain-language explanation of the forecast.
5. **API + dashboard** (`backend/`, `frontend/`) — route list, history chart, future date/time prediction with explanation, nearby events, and a congestion-coloured route map.
6. **Evaluation** (`evaluation/`, `tests/ui/`) — `event_effect.py` and `fusion_eval.py` measure the event effect and the end-to-end impact of fusion; the UI test suite runs against the live dashboard.

## Tech stack

Python · PyTorch · Hugging Face Transformers + PEFT (LoRA) · scikit-learn · Playwright · SQLite · FastAPI · React 19 · Vite · Chart.js · Leaflet / OpenStreetMap · Google Colab (A100)

## Data sources

Google Maps travel times are read from the public directions page through browser automation, and news comes from public RSS feeds — no API keys or billing. X (Twitter) has no logged-out access, so posts from the Bengaluru Traffic Police and civic accounts are read with a logged-in session whose cookies stay in a local `.env` (never committed; see `.env.example`).

## Running it

```bash
python -m venv venv
venv\Scripts\activate                 # source venv/bin/activate on Linux/macOS
pip install -r requirements.txt
playwright install chromium

python scraping/scheduler.py          # continuous collection (routes in scraping/routes_config.json)
uvicorn backend.main:app --port 8000  # API
cd frontend && npm install && npm run dev   # dashboard at http://localhost:5173
```

The models need weeks of collected data before they are meaningful, and the database and checkpoints are not in the repository. `docs/demo.md` walks through every component and how to reproduce the results; `python models/prediction/route_forecaster.py --verify` reproduces Model A's test MAE from a trained checkpoint.

## Repository layout

```
scraping/          collectors + scheduler, routes_config.json
models/prediction/ Model A (pretraining, fine-tuning, serving, baseline)
models/event_detection/  Model B (labelling helpers, Gemma fine-tuning, classifier)
fusion/            event matching and explanation
backend/           FastAPI app (database + services layers)
frontend/          React dashboard
evaluation/        event-effect and end-to-end fusion evaluation
tests/ui/          Playwright UI test suite and results
docs/              demo guide, run-safety notes
```
