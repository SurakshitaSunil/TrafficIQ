# TrafficIQ

Event-driven traffic prediction for smart routes. Forecasts route-specific traffic for a chosen future date and factors in real-world events (festivals, roadworks, public gatherings) detected via a fine-tuned Small Language Model.

**Author:** Surakshita Sunil (PES1PG25CA230) — MCA, PES University. Guide: Mr. Surendra Kumar.

## No registered APIs

Every data source in this project is either a public unauthenticated endpoint (Reddit's `.json` routes, RSS feeds) or accessed through web scraping (Google Maps, via browser automation). Nothing here requires a developer account, an API key, or a billing setup.

## Setup

```bash
python3 -m venv venv
source venv/bin/activate          # venv\Scripts\activate on Windows
pip install -r requirements.txt
playwright install chromium       # one-time, downloads the browser Playwright drives
```

## Project structure

See `docs/file_structure.md` for the full annotated layout. Quick map:

- `scraping/` — data collection (Google Maps scraper, Reddit fetcher, RSS fetcher, scheduler)
- `models/prediction/` — Model A: traffic prediction (pretrain on PeMS/METR-LA, fine-tune on local data)
- `models/event_detection/` — Model B: event detection (fine-tuned Gemma 3 270M)
- `fusion/` — combines Model A + Model B into one explainable prediction
- `backend/` — SQLite + service layer
- `frontend/` — React dashboard
- `evaluation/` — MAE/RMSE/MAPE, precision/recall, event-day vs. non-event-day comparison notebooks

## Running data collection

```bash
# Edit scraping/routes_config.json first with your actual routes
python scraping/scheduler.py
```

This runs continuously, polling Google Maps every 15–30 minutes per configured route, and pulling Reddit/RSS on a longer interval. Let it run in the background for several weeks — this is the real Indian traffic signal the prediction model fine-tunes on. See `docs/roadmap.md` for the full build sequence.
