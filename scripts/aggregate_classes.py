#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# Aggregator with optional --once flag and logging.

import os
import re
import json
import time
import hashlib
import datetime
import logging
import argparse
from typing import List, Dict, Any, Optional
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup
import schedule

try:
    from dateutil import parser as dateparser
except Exception:
    dateparser = None

JSON_PATH = "classes.json"
USER_AGENT = "Mozilla/5.0 (compatible; ClassAggBot/1.0; +https://example.com/bot)"
HEADERS = {"User-Agent": USER_AGENT}
DEFAULT_TIMEOUT = 15

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

def now_iso() -> str:
    return datetime.datetime.utcnow().replace(microsecond=0).isoformat() + "Z"

def md5_hash(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()

def safe_get(url: str) -> Optional[str]:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=DEFAULT_TIMEOUT)
        resp.raise_for_status()
        return resp.text
    except Exception as e:
        logging.debug("safe_get failed for %s: %s", url, e)
        return None

def parse_price(text: str) -> float:
    if not text:
        return 0.0
    text = text.strip()
    if re.search(r"\bfree\b", text, re.I):
        return 0.0
    m = re.search(r"\$\s*([0-9]+(?:\.[0-9]{1,2})?)", text)
    if m:
        try:
            return float(m.group(1))
        except Exception:
            return 0.0
    nums = re.findall(r"[0-9]+(?:\.[0-9]{1,2})?", text)
    if nums:
        try:
            return float(nums[0])
        except Exception:
            return 0.0
    return 0.0

def normalize_date(dt_str: str, reference: Optional[datetime.date] = None) -> Optional[str]:
    if not dt_str:
        return None
    dt_str = dt_str.strip()
    if dateparser:
        try:
            dt = dateparser.parse(dt_str, default=datetime.datetime.combine(reference or datetime.date.today(), datetime.time()))
            return dt.date().isoformat()
        except Exception:
            pass
    try:
        dt = datetime.datetime.strptime(dt_str, "%B %d, %Y")
        return dt.date().isoformat()
    except Exception:
        pass
    try:
        dt = datetime.datetime.strptime(dt_str, "%b %d, %Y")
        return dt.date().isoformat()
    except Exception:
        pass
    try:
        dt = datetime.datetime.strptime(dt_str + f", {datetime.date.today().year}", "%B %d, %Y")
        return dt.date().isoformat()
    except Exception:
        pass
    return None

def parse_time_component(t: str) -> Optional[datetime.time]:
    if not t:
        return None
    t = t.strip().lower().replace(".", "")
    if t in ("noon", "midday"):
        return datetime.time(12, 0)
    if t == "midnight":
        return datetime.time(0, 0)
    m = re.match(r"^([0-9]{1,2})(?::([0-9]{2}))?\s*(am|pm)?$", t)
    if not m:
        try:
            tt = datetime.datetime.strptime(t, "%H:%M")
            return tt.time()
        except Exception:
            pass
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or "0")
    mer = m.group(3)
    if mer:
        if mer == "pm" and hour != 12:
            hour += 12
        if mer == "am" and hour == 12:
            hour = 0
    return datetime.time(hour % 24, minute)

def parse_time_range(text: str) -> (str, str):
    if not text:
        return "", ""
    text = text.strip()
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("–", "-").replace("—", "-")
    parts = [p.strip() for p in re.split(r"\s*-\s*|\s*–\s*|\s*—\s*|\u2013|\u2014|\u2012|\u2011|\u2010", text) if p.strip()]
    if len(parts) == 1:
        t = parse_time_component(re.sub(r"\s+", " ", parts[0]))
        if t:
            return t.strftime("%H:%M"), ""
        return "", ""
    start = parse_time_component(parts[0])
    end = parse_time_component(parts[1])
    s = start.strftime("%H:%M") if start else ""
    e = end.strftime("%H:%M") if end else ""
    return s, e

def build_class_id(source: str, title: str, date: str, venue_name: str) -> str:
    concat = "|".join([source or "", title or "", date or "", venue_name or ""])
    return md5_hash(concat)

def load_existing() -> Dict[str, Any]:
    if not os.path.exists(JSON_PATH):
        return {}
    try:
        with open(JSON_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
            return {}
    except Exception:
        return {}

def save_existing(data: Dict[str, Any]) -> None:
    tmp = JSON_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, JSON_PATH)

def merge_records(existing: Dict[str, Any], new_records: List[Dict[str, Any]]) -> Dict[str, Any]:
    now = now_iso()
    out = dict(existing)
    for rec in new_records:
        cid = rec.get("class_id")
        if not cid:
            continue
        rec = dict(rec)
        rec.setdefault("source", "")
        rec.setdefault("title", "")
        rec.setdefault("date", "")
        rec.setdefault("start_time", "")
        rec.setdefault("end_time", "")
        rec.setdefault("price", 0.0)
        rec.setdefault("venue_name", "")
        rec.setdefault("address", "")
        rec.setdefault("signup_url", "")
        rec.setdefault("description", "")
        if cid in out:
            existing_rec = out[cid]
            changed = {}
            for field in ("date", "start_time", "end_time", "price"):
                new_val = rec.get(field)
                old_val = existing_rec.get(field)
                if field == "price":
                    try:
                        new_num = float(new_val or 0.0)
                    except Exception:
                        new_num = 0.0
                    try:
                        old_num = float(old_val or 0.0)
                    except Exception:
                        old_num = 0.0
                    if abs(new_num - old_num) > 1e-6:
                        changed[field] = old_val
                else:
                    if (new_val or "") != (old_val or ""):
                        changed[field] = old_val
            if changed:
                prev = existing_rec.get("previous", {})
                prev_entry = {"changed_at": now, "values": changed}
                if isinstance(prev.get("history"), list):
                    prev_history = prev.get("history")
                else:
                    prev_history = prev.get("history", [])
                prev_history.append(prev_entry)
                existing_rec["previous"] = {"history": prev_history}
            for k, v in rec.items():
                existing_rec[k] = v
            existing_rec["last_seen"] = now
            existing_rec.setdefault("created_at", existing_rec.get("created_at", now))
            out[cid] = existing_rec
        else:
            rec["created_at"] = now
            rec["last_seen"] = now
            out[cid] = rec
    return out

def fetch_nyc_parks() -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    url = "https://www.nycgovparks.org/events"
    html = safe_get(url)
    if not html:
        logging.info("NYC Parks page not reachable")
        return results
    soup = BeautifulSoup(html, "html.parser")
    candidates = soup.find_all(lambda tag: tag.name in ("article", "div", "li") and tag.get("class") and any("event" in c.lower() for c in tag.get("class")))
    if not candidates:
        candidates = soup.select(".views-row, .event-list-item, .park-event, article")
    for node in candidates:
        try:
            title = ""
            tnode = node.find(["h3", "h2", "a"])
            if tnode:
                title = tnode.get_text(strip=True)
            date_text = ""
            date_node = node.find("time")
            if date_node:
                date_text = date_node.get_text(" ", strip=True)
            else:
                dn = node.select_one(".date, .event-date, .views-field-field-date")
                if dn:
                    date_text = dn.get_text(" ", strip=True)
            times_text = ""
            time_node = node.select_one(".time, .event-time, .views-field-field-time")
            if time_node:
                times_text = time_node.get_text(" ", strip=True)
            else:
                m = re.search(r"(\d{1,2}[:.\d{0,2}]*\s*(?:am|pm|a\.m\.|p\.m\.)?)\s*(?:[-–—]|to)\s*(\d{1,2}[:.\d{0,2}]*\s*(?:am|pm|a\.m\.|p\.m\.)?)", date_text, re.I)
                if m:
                    times_text = m.group(0)
            venue_name = ""
            address = ""
            venue_node = node.select_one(".event-location, .venue, .views-field-field-location")
            if venue_node:
                venue_name = venue_node.get_text(" ", strip=True)
            categories = []
            cats = node.select(".category a, .field-name-field-category a, .event-category, .tags a")
            for c in cats:
                text = c.get_text(strip=True)
                if text:
                    categories.append(text)
            desc = ""
            desc_node = node.select_one(".description, .event-description, .views-field-body, p")
            if desc_node:
                desc = desc_node.get_text(" ", strip=True)
            price = 0.0
            if re.search(r"\bfree\b", node.get_text(" ", strip=True), re.I):
                price = 0.0
            signup_url = ""
            link = node.find("a", href=True)
            if link:
                href = link["href"]
                signup_url = urljoin("https://www.nycgovparks.org", href)
            date_iso = None
            start_time = ""
            end_time = ""
            if date_text:
                mdate = re.search(r"([A-Za-z]+\.?\s+\d{1,2}(?:,?\s*\d{4})?)", date_text)
                if mdate:
                    date_iso = normalize_date(mdate.group(1))
                mtime = re.search(r"(\d{1,2}(?::\d{2})?\s*(?:a\.m\.|p\.m\.|am|pm)?\s*(?:[-–—to]+)\s*\d{1,2}(?::\d{2})?\s*(?:a\.m\.|p\.m\.|am|pm)?)", date_text, re.I)
                if mtime:
                    start_time, end_time = parse_time_range(mtime.group(1))
            if not date_iso and date_node:
                date_iso = normalize_date(date_node.get_text(" ", strip=True))
            if not date_iso:
                date_iso = datetime.date.today().isoformat()
            if times_text and (not start_time and not end_time):
                start_time, end_time = parse_time_range(times_text)
            rec = {
                "source": "NYC Parks",
                "title": title,
                "category": categories,
                "date": date_iso,
                "start_time": start_time,
                "end_time": end_time,
                "venue_name": venue_name,
                "address": address,
                "price": float(price),
                "signup_url": signup_url,
                "description": desc,
            }
            rec["class_id"] = build_class_id(rec["source"], rec["title"], rec["date"], rec["venue_name"])
            results.append(rec)
        except Exception:
            continue
    unique = {}
    for r in results:
        unique[r["class_id"]] = r
    return list(unique.values())

... (truncated for brevity in tool input)