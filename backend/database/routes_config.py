import json

from backend.config import ROUTES_CONFIG_PATH


def load_routes() -> list[dict]:
    """Reads scraping/routes_config.json fresh each call — the file is tiny and this
    keeps the backend from serving stale route metadata if it's edited while running."""
    with open(ROUTES_CONFIG_PATH, "r", encoding="utf-8") as f:
        config = json.load(f)
    return config.get("routes", [])
