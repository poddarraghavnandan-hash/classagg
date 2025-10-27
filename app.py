# Flask web UI for class-aggregator
# - Reads classes.json on each request (with simple caching based on file mtime)
# - Exposes /classes JSON API with filtering
# - Serves a simple HTML page at / to view and filter classes
#
# This file also starts the background scheduler (if available in the project)
# in a daemon thread and runs the Flask server on port 5000.
#
# Keep dependencies minimal: Flask + standard library.

from flask import Flask, render_template, request, jsonify
import threading
import json
import os
import time
from datetime import datetime, date
from typing import List, Dict, Any, Optional

app = Flask(__name__)

# Path to the classes JSON file produced by the scrapers
CLASSES_JSON_PATH = os.path.join(os.path.dirname(__file__), "classes.json")

# Simple cache to avoid reloading file unnecessarily.
_classes_cache: List[Dict[str, Any]] = []
_classes_mtime: Optional[float] = None
_cache_lock = threading.Lock()

def load_classes(force_reload: bool = False) -> List[Dict[str, Any]]:
    """
    Load classes from CLASSES_JSON_PATH. Uses a simple mtime-based cache.
    Returns a list of dicts. If file is missing or invalid, returns empty list.
    """
    global _classes_cache, _classes_mtime
    try:
        mtime = os.path.getmtime(CLASSES_JSON_PATH)
    except FileNotFoundError:
        # No data yet
        with _cache_lock:
            _classes_cache = []
            _classes_mtime = None
        return []

    with _cache_lock:
        if force_reload or _classes_mtime is None or mtime != _classes_mtime:
            try:
                with open(CLASSES_JSON_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        _classes_cache = data
                    elif isinstance(data, dict) and "classes" in data and isinstance(data["classes"], list):
                        _classes_cache = data["classes"]
                    else:
                        # Unknown structure, attempt to coerce to list
                        _classes_cache = list(data)
            except Exception:
                # On any error, clear cache and return empty list
                _classes_cache = []
            _classes_mtime = mtime
    return _classes_cache

def _parse_iso_date(value: str) -> Optional[date]:
    """
    Try to parse a date string in several ISO-like formats. Return a date or None.
    Accepts:
      - YYYY-MM-DD
      - YYYY-MM-DDTHH:MM:SS...
      - YYYY-MM-DD HH:MM:SS
    """
    if not value or not isinstance(value, str):
        return None
    try:
        # datetime.fromisoformat handles both date and datetime
        dt = datetime.fromisoformat(value)
        return dt.date()
    except Exception:
        pass
    # fallback: try splitting at space
    try:
        d = value.split("T")[0].split(" ")[0]
        return date.fromisoformat(d)
    except Exception:
        return None

def _parse_time_string(value: str) -> Optional[str]:
    """
    Try to extract a time string (HH:MM) from a datetime or time string.
    """
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
        return dt.strftime("%H:%M")
    except Exception:
        pass
    # try basic HH:MM extraction
    parts = value.split("T")
    if len(parts) > 1:
        t = parts[1]
        return t.split(":")[0] + ":" + t.split(":")[1] if ":" in t else None
    if ":" in value:
        # take first occurrence of HH:MM
        tokens = value.split()
        for tok in tokens:
            if ":" in tok:
                segs = tok.split(":")
                if len(segs) >= 2:
                    return f"{segs[0]}:{segs[1][:2]}"
    return None

def extract_date_and_time(item: Dict[str, Any]) -> (Optional[date], Optional[str]):
    """
    Heuristic extraction of a date and a time for a class item.
    Looks for keys: 'date', 'start', 'start_date', 'datetime', 'time'
    """
    date_keys = ["date", "start_date", "start", "datetime", "event_date"]
    time_keys = ["time", "start_time", "start"]

    found_date = None
    found_time = None

    for k in date_keys:
        if k in item and item[k]:
            d = _parse_iso_date(str(item[k]))
            if d:
                found_date = d
                break

    for k in time_keys:
        if k in item and item[k]:
            t = _parse_time_string(str(item[k]))
            if t:
                found_time = t
                break

    # final fallback: if start contains datetime string, parse both
    if not found_date and "start" in item and isinstance(item["start"], str):
        d = _parse_iso_date(item["start"])
        if d:
            found_date = d
    if not found_time and "start" in item and isinstance(item["start"], str):
        t = _parse_time_string(item["start"])
        if t:
            found_time = t

    return found_date, found_time

def matches_category(item: Dict[str, Any], categories: List[str]) -> bool:
    """
    Case-insensitive matching of item's category against a list of categories.
    If item has multiple categories (list), any match qualifies.
    If categories list is empty, always True.
    """
    """
    if not categories:
        return True
    raw = item.get("category") or item.get("categories") or item.get("tag") or item.get("tags")
    if not raw:
        return False
    if isinstance(raw, list):
        item_cats = [str(x).strip().lower() for x in raw if x]
    else:
        # comma-separated string or single category
        item_cats = [c.strip().lower() for c in str(raw).split(",") if c.strip()]
    query_cats = [c.strip().lower() for c in categories if c.strip()]
    return any(ic in query_cats or any(qc in ic for qc in query_cats) for ic in item_cats)

def matches_borough(item: Dict[str, Any], borough: Optional[str]) -> bool:
    if not borough:
        return True
    raw = item.get("borough") or item.get("neighborhood") or item.get("venue_borough")
    if not raw:
        return False
    return borough.strip().lower() == str(raw).strip().lower()

def filter_classes(
    data: List[Dict[str, Any]],
    categories: Optional[List[str]] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    borough: Optional[str] = None,
    q: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Filter the provided classes list and return a new list that matches the criteria.
    Search query `q` looks in title and venue.
    """
    out = []
    categories = categories or []
    q_low = q.strip().lower() if q else None

    for item in data:
        d, t = extract_date_and_time(item)

        # date range filter
        if date_from and (not d or d < date_from):
            continue
        if date_to and (not d or d > date_to):
            continue

        # category filter
        if categories and not matches_category(item, categories):
            continue

        # borough filter
        if borough and not matches_borough(item, borough):
            continue

        # search filter
        if q_low:
            title = str(item.get("title") or item.get("name") or "").lower()
            venue = str(item.get("venue") or item.get("location") or "").lower()
            if q_low not in title and q_low not in venue:
                continue

        # Add parsed date/time for template use (do not overwrite originals)
        enriched = dict(item)
        enriched["_parsed_date"] = d.isoformat() if d else ""
        enriched["_parsed_time"] = t or ""
        out.append(enriched)

    # sort by date (ascending) then time
    def sort_key(it):
        pd = it.get("_parsed_date") or ""
        pt = it.get("_parsed_time") or ""
        return (pd, pt)

    out.sort(key=sort_key)
    return out

@app.route("/classes")
def classes_api():
    """
    JSON API endpoint to return classes with optional filters:
      - category: comma separated list
      - date_from: YYYY-MM-DD
      - date_to: YYYY-MM-DD
      - borough: e.g., Manhattan
      - q: search query for title/venue
    """
    data = load_classes()

    # parse query params
    category_param = request.args.get("category", "")
    categories = [c.strip() for c in category_param.split(",") if c.strip()] if category_param else []

    date_from = None
    date_to = None
    df = request.args.get("date_from")
    dt = request.args.get("date_to")
    try:
        if df:
            date_from = date.fromisoformat(df)
    except Exception:
        date_from = None
    try:
        if dt:
            date_to = date.fromisoformat(dt)
    except Exception:
        date_to = None

    borough = request.args.get("borough")
    q = request.args.get("q")

    filtered = filter_classes(data, categories=categories, date_from=date_from, date_to=date_to, borough=borough, q=q)
    return jsonify(filtered)

@app.route("/")
def index():
    """
    Simple HTML page that displays a table of upcoming classes with filters.
    Uses GET form so query params are visible and the same filtering logic is used.
    """
    # load and parse query parameters (same as API)
    data = load_classes()

    category_param = request.args.get("category", "")
    categories = [c.strip() for c in category_param.split(",") if c.strip()] if category_param else []

    date_from = None
    date_to = None
    df = request.args.get("date_from")
    dt = request.args.get("date_to")
    try:
        if df:
            date_from = date.fromisoformat(df)
    except Exception:
        date_from = None
    try:
        if dt:
            date_to = date.fromisoformat(dt)
    except Exception:
        date_to = None

    borough = request.args.get("borough")
    q = request.args.get("q")

    filtered = filter_classes(data, categories=categories, date_from=date_from, date_to=date_to, borough=borough, q=q)

    # compute distinct categories and boroughs for dropdowns
    all_categories = set()
    all_boroughs = set()
    for item in data:
        raw = item.get("category") or item.get("categories") or item.get("tags") or item.get("tag")
        if raw:
            if isinstance(raw, list):
                for c in raw:
                    if c:
                        all_categories.add(str(c).strip())
            else:
                for c in str(raw).split(","):
                    if c.strip():
                        all_categories.add(c.strip())
        br = item.get("borough") or item.get("neighborhood") or item.get("venue_borough")
        if br:
            all_boroughs.add(str(br).strip())

    categories_sorted = sorted([c for c in all_categories if c])
    boroughs_sorted = sorted([b for b in all_boroughs if b])

    # preserve current filter values for the form
    current_filters = {
        "category": category_param,
        "date_from": df or "",
        "date_to": dt or "",
        "borough": borough or "",
        "q": q or "",
    }

    return render_template(
        "index.html",
        classes=filtered,
        categories=categories_sorted,
        boroughs=boroughs_sorted,
        filters=current_filters,
    )

def _noop_scheduler():
    """
    Fallback scheduler if the project does not provide one.
    This will simply sleep forever (daemon thread) so the app can continue.
    """
    while True:
        time.sleep(3600)

def start_project_scheduler_in_background():
    """
    Try to start the project's scheduler (if defined) in a background daemon thread.
    The project's scheduler entrypoint is expected to be a callable named start_scheduler.
    If not found, start a no-op daemon that does nothing.
    """
    try:
        # Attempt to import a project scheduler or scraping module. Adjust names as needed.
        # Prefer a function start_scheduler() if present.
        import scrapers  # type: ignore
    except Exception:
        try:
            import scheduler  # type: ignore
        except Exception:
            scr_job = None
        else:
            scr_job = getattr(scheduler, "start_scheduler", None)
    else:
        scr_job = getattr(scrapers, "start_scheduler", None) or getattr(scrapers, "start", None) or getattr(scrapers, "run_scheduler", None)

    if callable(scr_job):
        t = threading.Thread(target=scr_job, daemon=True, name="project-scheduler-thread")
        t.start()
    else:
        # If no scheduler found, start a lightweight idling thread so behavior is consistent.
        t = threading.Thread(target=_noop_scheduler, daemon=True, name="noop-scheduler-thread")
        t.start()

def main():
    """
    Entrypoint to start scheduler in background and then run Flask app.
    """
    start_project_scheduler_in_background()
    # Start Flask server on port 5000. Disable reloader to avoid double invocation of scheduler.
    app.run(host="0.0.0.0", port=5000, use_reloader=False)

if __name__ == "__main__":
    main()