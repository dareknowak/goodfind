#!/usr/bin/env python3
"""Goodfind: a small local shopping search and price watcher."""
from __future__ import annotations

import json
import base64
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote_plus, unquote, urlparse, parse_qsl, urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
DB_PATH = DATA / "goodfind.sqlite3"
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
NOTIFIER_APP = ROOT / "notifications" / "GoodfindNotify.app"
HOST, PORT = "127.0.0.1", 8765
MAX_HTML = 4_000_000
SEEDS = [
    ("MacBook Pro 14\u2033 \u00b7 M5 Pro \u00b7 24 GB RAM", "MacBook Pro 14 M5 Pro 24GB"),
    ("iPhone 17 Pro \u00b7 256 GB", "iPhone 17 Pro 256GB"),
    ("iPhone 18 Pro \u00b7 256 GB", "iPhone 18 Pro 256GB"),
    ("Zipp XPLR 303 S wheelset", "Zipp XPLR 303 S wheelset set"),
    ("Pro-Ject A1.2 turntable", "Pro-Ject A1.2"),
]
COUNTRIES = {
    "pl": {"name": "Poland", "region": "pl-pl", "suffix": "Poland price shop"},
    "de": {"name": "Germany", "region": "de-de", "suffix": "Deutschland Preis Händler"},
    "cz": {"name": "Czechia", "region": "cz-cz", "suffix": "Česko cena obchod"},
    "sk": {"name": "Slovakia", "region": "sk-sk", "suffix": "Slovensko cena obchod"},
    "lt": {"name": "Lithuania", "region": "lt-lt", "suffix": "Lietuva kaina parduotuvė"},
}
DEFAULT_COUNTRIES = ["pl", "de", "cz", "sk", "lt"]
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
SEARCH_LOCK = threading.Lock()
SCHEDULER_LOCK = threading.Lock()
LAST_CHECK = 0.0
SEARCH_STATUS = {"active": False, "message": "Ready", "updated_at": None, "blocked": False}
RATE_CACHE: Dict[str, Any] = {"at": 0.0, "rates": {}}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=20)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con


def init_db() -> None:
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            label TEXT NOT NULL,
            query TEXT NOT NULL UNIQUE,
            favorite INTEGER NOT NULL DEFAULT 0,
            countries TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS offers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
            url TEXT NOT NULL,
            title TEXT NOT NULL,
            source TEXT NOT NULL,
            seller TEXT,
            currency TEXT,
            price REAL,
            price_pln REAL,
            availability TEXT NOT NULL DEFAULT 'unknown',
            condition TEXT NOT NULL DEFAULT 'unknown',
            ships_to_pl INTEGER,
            checked_at TEXT NOT NULL,
            last_notified_price REAL,
            UNIQUE(product_id, url)
        );
        CREATE TABLE IF NOT EXISTS observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            offer_id INTEGER NOT NULL REFERENCES offers(id) ON DELETE CASCADE,
            checked_at TEXT NOT NULL,
            price REAL,
            currency TEXT,
            price_pln REAL,
            availability TEXT,
            condition TEXT
        );
        CREATE INDEX IF NOT EXISTS observations_offer_time ON observations(offer_id, checked_at);
        """)
        offer_cols = {r["name"] for r in con.execute("PRAGMA table_info(offers)")}
        if "price_pln" not in offer_cols: con.execute("ALTER TABLE offers ADD COLUMN price_pln REAL")
        obs_cols = {r["name"] for r in con.execute("PRAGMA table_info(observations)")}
        if "price_pln" not in obs_cols: con.execute("ALTER TABLE observations ADD COLUMN price_pln REAL")
        for label, query in SEEDS:
            con.execute("INSERT OR IGNORE INTO products(label,query,favorite,countries,created_at) VALUES(?,?,1,?,?)",
                        (label, query, json.dumps(DEFAULT_COUNTRIES), now_iso()))


class DDGParser:
    """Fallback parser for DuckDuckGo's lightweight HTML results page."""
    def __init__(self) -> None:
        from html.parser import HTMLParser
        class Parser(HTMLParser):
            def __init__(self, outer):
                super().__init__(); self.outer=outer; self.capture=False; self.href=None; self.parts=[]
            def handle_starttag(self, tag, attrs):
                a=dict(attrs)
                if tag == "a" and "result__a" in a.get("class", ""):
                    self.capture=True; self.href=a.get("href"); self.parts=[]
            def handle_data(self, data):
                if self.capture: self.parts.append(data)
            def handle_endtag(self, tag):
                if tag == "a" and self.capture:
                    self.outer.results.append({"url": self.href or "", "title": " ".join(self.parts).strip(), "snippet": ""})
                    self.capture=False
        self.results: List[Dict[str, str]] = []
        self.parser=Parser(self)
    def feed(self, markup: str) -> List[Dict[str, str]]:
        self.parser.feed(markup)
        return self.results


def ddg_url(query: str, region: str) -> str:
    return "https://html.duckduckgo.com/html/?q=" + quote_plus(query) + "&kl=" + quote_plus(region)


def unwrap_url(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url)
    if parsed.netloc.endswith("duckduckgo.com"):
        params = dict(parse_qsl(parsed.query))
        if params.get("uddg"):
            url = unquote(params["uddg"])
    elif parsed.netloc.endswith("bing.com"):
        params = dict(parse_qsl(parsed.query))
        target = params.get("u", "")
        if target.startswith("a1"):
            target = target[2:]
        if target:
            try:
                decoded = base64.urlsafe_b64decode(target + "=" * (-len(target) % 4)).decode("utf-8", "ignore")
                if decoded.startswith(("http://", "https://")): url = decoded
            except Exception:
                pass
    url = unescape(url)
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    if parsed.hostname.endswith("duckduckgo.com") or parsed.hostname.endswith("google.com"):
        return ""
    return url


def search_with_bing(query: str, country_codes: List[str], max_seconds: float = 18.0) -> Dict[str, Any]:
    """No-key fallback using Bing's personal-use RSS view, then public HTML."""
    deadline = time.monotonic() + max_seconds
    unique: Dict[str, Dict[str, str]] = {}
    blocked = False
    # Bing RSS stays readable when its dynamic shopping page only renders chrome.
    # It is used locally as a lightweight results view; product pages are still
    # fetched and checked before any offer is shown or saved.
    for code in country_codes:
        if time.monotonic() >= deadline: break
        cc = {"pl": "PL", "de": "DE", "cz": "CZ", "sk": "SK", "lt": "LT"}.get(code, "PL")
        params = urlencode({"format": "rss", "q": query, "cc": cc, "setlang": code})
        try:
            req = Request("https://www.bing.com/search?" + params, headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml,application/xml,text/xml"})
            with urlopen(req, timeout=max(2, min(6, int(deadline - time.monotonic())))) as response:
                root = ET.fromstring(response.read(500_000))
            for entry in root.findall(".//item"):
                title = unescape(entry.findtext("title", "")).strip()
                link = unwrap_url(entry.findtext("link", "").strip())
                snippet = re.sub(r"\s+", " ", unescape(entry.findtext("description", ""))).strip()
                if link and title and link not in unique:
                    unique[link] = {"url": link, "title": title[:240], "snippet": snippet[:1000], "country": code, "engine": "Bing"}
            if len(unique) >= 24: break
        except Exception:
            continue
    if unique:
        return {"results": list(unique.values())[:24], "blocked": False}
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path=str(CHROME) if CHROME.exists() else None)
            page = browser.new_page(user_agent=USER_AGENT, viewport={"width": 1365, "height": 900})
            for code in country_codes:
                remaining = deadline - time.monotonic()
                if remaining <= 0.5: break
                cc = {"pl": "PL", "de": "DE", "cz": "CZ", "sk": "SK", "lt": "LT"}.get(code, "PL")
                suffix = COUNTRIES[code]["suffix"]
                url = "https://www.bing.com/search?q=" + quote_plus(f'"{query}" {suffix}') + "&cc=" + cc + "&setlang=" + code
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=max(1200, min(5000, int(remaining * 1000))))
                    body = page.locator("body").inner_text(timeout=1200)
                    if is_human_challenge(body):
                        blocked = True
                        break
                    rows = page.locator("a").evaluate_all("""els => els.map(a => {
                      let n=a, card='';
                      for(let i=0;i<5 && n;i++,n=n.parentElement){
                        const t=(n.innerText||'').trim();
                        if(/(?:Current Price|\d[\d., ]{2,}\s?(?:zł|PLN|€|EUR|CZK|Kč))/i.test(t) && t.length<1600){card=t;break;}
                      }
                      return {url:a.href,title:(a.innerText||a.getAttribute('aria-label')||a.getAttribute('title')||'').trim(),snippet:card||a.parentElement?.innerText||''};
                    })""")
                    for row in rows:
                        link = unwrap_url(row.get("url", ""))
                        details = (row.get("title", "") + " " + row.get("snippet", "")).strip()
                        if not link or not details or not re.search(r"(?:Current Price|\d[\d., ]{2,}\s?(?:zł|PLN|€|EUR|CZK|Kč))", details, re.I): continue
                        if link not in unique:
                            unique[link] = {"url": link, "title": row.get("title", "").strip()[:240], "snippet": details[:1000], "country": code, "engine": "Bing"}
                except Exception:
                    continue
                if len(unique) >= 24: break
            browser.close()
    except Exception:
        return {"results": [], "blocked": blocked}
    return {"results": list(unique.values())[:24], "blocked": blocked}


def is_human_challenge(value: str) -> bool:
    text = (value or "").lower()
    return any(term in text for term in ("complete this challenge", "select all squares", "verify you are human", "captcha", "unfortunately, bots use duckduckgo"))


def search_with_playwright(query: str, country_codes: List[str], limit: int = 50, max_seconds: float = 18.0) -> Dict[str, Any]:
    """Search DuckDuckGo in local Chrome; use stdlib fetch only if needed."""
    results: List[Dict[str, str]] = []
    unique = set()
    blocked = False
    deadline = time.monotonic() + max_seconds
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            if CHROME.exists():
                browser = p.chromium.launch(headless=True, executable_path=str(CHROME))
            else:
                browser = p.chromium.launch(headless=True)
            page = browser.new_page(user_agent=USER_AGENT, viewport={"width": 1280, "height": 900})
            for code in country_codes:
                remaining = deadline - time.monotonic()
                if remaining <= 0.5: break
                cfg = COUNTRIES[code]
                q = f'"{query}" {cfg["suffix"]}'
                try:
                    page.goto(ddg_url(q, cfg["region"]), wait_until="domcontentloaded", timeout=max(1000, min(4500, int(remaining * 1000))))
                    body_text = page.locator("body").inner_text(timeout=1000)
                    if is_human_challenge(body_text):
                        blocked = True
                        break
                    remaining = deadline - time.monotonic()
                    page.locator("a.result__a").first.wait_for(timeout=max(500, min(1200, int(remaining * 1000))))
                    rows = page.locator("a.result__a").evaluate_all("els => els.map(a => ({url:a.href,title:a.innerText||'',snippet:a.parentElement?.parentElement?.innerText||''}))")
                except Exception:
                    rows = []
                for row in rows:
                    link = unwrap_url(row.get("url", ""))
                    if link and link not in unique:
                        unique.add(link); results.append({"url": link, "title": unescape(row.get("title", "")).strip(), "snippet": unescape(row.get("snippet", "")).strip(), "country": code})
                if len(results) >= limit:
                    break
            browser.close()
    except Exception:
        pass
    if not results and not blocked:
        # A small direct HTML request is a light fallback if Chrome cannot start.
        for code in country_codes:
            remaining = deadline - time.monotonic()
            if remaining <= 0.5: break
            cfg = COUNTRIES[code]
            parser = DDGParser()
            try:
                req = Request(ddg_url(f'"{query}" {cfg["suffix"]}', cfg["region"]), headers={"User-Agent": USER_AGENT})
                with urlopen(req, timeout=max(1, min(3, int(remaining)))) as response:
                    markup = response.read(MAX_HTML).decode("utf-8", "ignore")
                    if is_human_challenge(re.sub(r"<[^>]+>", " ", unescape(markup))):
                        blocked = True
                        break
                    parser.feed(markup)
                for row in parser.results:
                    link = unwrap_url(row["url"])
                    if link and link not in unique:
                        unique.add(link); row["url"]=link; row["country"]=code; results.append(row)
            except Exception:
                continue
    return {"results": results[:limit], "blocked": blocked}


def get_page_source(url: str, timeout: int = 10) -> str:
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"})
    with urlopen(req, timeout=timeout) as response:
        return response.read(MAX_HTML).decode("utf-8", "ignore")


def eur_rates() -> Dict[str, float]:
    """ECB daily reference rates, cached in memory for six hours."""
    if RATE_CACHE["rates"] and time.time() - RATE_CACHE["at"] < 21600:
        return RATE_CACHE["rates"]
    req = Request("https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml", headers={"User-Agent": "Goodfind/0.2"})
    with urlopen(req, timeout=8) as response:
        root = ET.fromstring(response.read(100_000))
    rates = {node.attrib["currency"]: float(node.attrib["rate"]) for node in root.findall(".//{*}Cube[@currency]")}
    rates["EUR"] = 1.0
    RATE_CACHE.update({"at": time.time(), "rates": rates})
    return rates


def as_pln(amount: Optional[float], currency: Optional[str]) -> Optional[float]:
    if amount is None or not currency: return None
    currency = currency.upper()
    if currency == "PLN": return round(float(amount), 2)
    try:
        rates = eur_rates()
        return round(float(amount) * rates["PLN"] / rates[currency], 2)
    except Exception:
        return None


def get_page_source_browser(url: str) -> str:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=str(CHROME) if CHROME.exists() else None)
        page = browser.new_page(user_agent=USER_AGENT)
        page.goto(url, wait_until="domcontentloaded", timeout=18000)
        page.wait_for_timeout(700)
        html = page.content()
        browser.close()
        return html[:MAX_HTML]


def jsonld_blocks(html_text: str) -> List[Any]:
    blocks = []
    for match in re.finditer(r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>", html_text, re.I | re.S):
        raw = match.group(1).strip()
        try: blocks.append(json.loads(raw))
        except Exception: continue
    return blocks


def text_fields(html_text: str) -> Tuple[str, str]:
    title = ""
    mt = re.search(r"<meta[^>]+property=[\"']og:title[\"'][^>]+content=[\"']([^\"']+)", html_text, re.I)
    if mt: title = unescape(mt.group(1))
    if not title:
        mt = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.I | re.S)
        if mt: title = re.sub(r"\s+", " ", unescape(mt.group(1))).strip()
    body = re.sub(r"<script[^>]*>.*?</script>|<style[^>]*>.*?</style>|<[^>]+>", " ", html_text, flags=re.I | re.S)
    body = re.sub(r"\s+", " ", unescape(body)).lower()
    return title, body


def iter_dicts(value: Any):
    if isinstance(value, dict):
        yield value
        for child in value.values(): yield from iter_dicts(child)
    elif isinstance(value, list):
        for child in value: yield from iter_dicts(child)


def ends(value: Any, *suffixes: str) -> bool:
    if isinstance(value, dict): value = value.get("@id", "")
    if isinstance(value, list): return any(ends(v, *suffixes) for v in value)
    val = str(value or "").lower()
    return any(val.rstrip("/").endswith(s.lower()) for s in suffixes)


def extract_product(html_text: str, result: Dict[str, str]) -> Optional[Dict[str, Any]]:
    title, body = text_fields(html_text)
    title = title or result.get("title", "")
    if not title: return None
    negative = ("used", "pre-owned", "refurbished", "open box", "open-box", "używany", "uzywany", "powystawowy", "odnowiony")
    text_for_flags = (title + " " + body).lower()
    returned = any(x in title.lower() for x in ("po zwrocie", "towar ze zwrotu", "returned item", "customer return")) or any(x in body for x in ("produkt po zwrocie", "towar ze zwrotu", "returned item", "customer return"))
    used_by_text = any(x in title.lower() for x in negative) or any(x in body for x in ("produkt używany", "produkt uzywany", "condition: used", "refurbished product"))
    product_data = []
    for block in jsonld_blocks(html_text):
        for item in iter_dicts(block):
            typ = item.get("@type", "")
            types = typ if isinstance(typ, list) else [typ]
            if any(str(t).lower() in ("product", "individualproduct", "productgroup") for t in types):
                product_data.append(item)
    if not product_data:
        return {"title": title, "url": result["url"], "source": urlparse(result["url"]).hostname or "Store", "price": None, "currency": None, "availability": "unknown", "condition": "unknown", "ships_to_pl": None, "returned": returned, "verified": False, "reason": "No structured product data found"}
    item = product_data[0]
    offers = item.get("offers", [])
    if isinstance(offers, dict): offers = [offers]
    if not isinstance(offers, list): offers = []
    best = None
    for offer in offers:
        if not isinstance(offer, dict): continue
        price = offer.get("price") or offer.get("lowPrice")
        try: price = float(str(price).replace(",", "."))
        except Exception: price = None
        if price is None: continue
        availability = offer.get("availability", "")
        stock = "in_stock" if ends(availability, "InStock", "LimitedAvailability") else "out_of_stock" if ends(availability, "OutOfStock", "SoldOut", "Discontinued") else "unknown"
        condition_value = offer.get("itemCondition", "")
        if ends(condition_value, "ReturnedCondition"): returned = True
        condition = "new" if ends(condition_value, "NewCondition") else "used" if ends(condition_value, "UsedCondition", "RefurbishedCondition", "DamagedCondition", "ReturnedCondition") else "used" if used_by_text else "new" if re.search(r"\b(nowy|nowe|fabrycznie nowy|new condition|brand new|sealed)\b", title, re.I) else "unknown"
        currency = offer.get("priceCurrency") or item.get("priceCurrency")
        seller = offer.get("seller")
        if isinstance(seller, dict): seller = seller.get("name")
        shipping = offer.get("shippingDetails") or {}
        if isinstance(shipping, list): shipping = shipping[0] if shipping else {}
        dest = shipping.get("shippingDestination", {}) if isinstance(shipping, dict) else {}
        if isinstance(dest, list): dest = dest[0] if dest else {}
        addr = dest.get("addressCountry", "") if isinstance(dest, dict) else ""
        if isinstance(addr, dict): addr = addr.get("name") or addr.get("@id", "")
        ships = True if str(addr).upper() in ("PL", "POL", "POLAND", "POLSKA") else None
        host = (urlparse(result["url"]).hostname or "").lower()
        if host.endswith(".pl"): ships = True
        if "wysyłka do polski" in body or "dostawa do polski" in body or "ships to poland" in body or "delivery to poland" in body: ships = True
        candidate = {"title": item.get("name") or title, "url": result["url"], "source": host.removeprefix("www."), "seller": seller, "price": price, "currency": currency, "availability": stock, "condition": condition, "ships_to_pl": ships, "returned": returned, "verified": stock == "in_stock" and condition == "new" and not returned and ships is True}
        if best is None or price < best["price"]: best = candidate
    return best or {"title": title, "url": result["url"], "source": urlparse(result["url"]).hostname or "Store", "price": None, "currency": None, "availability": "unknown", "condition": "unknown", "ships_to_pl": None, "returned": returned, "verified": False, "reason": "Price unavailable"}


def verify_result(result: Dict[str, str], timeout: int = 3) -> Optional[Dict[str, Any]]:
    link = result.get("url", "")
    try:
        source = get_page_source(link, timeout=timeout)
    except Exception:
        return None
    try: return extract_product(source, result)
    except Exception: return None


def normalized_product_text(value: str) -> str:
    text = (value or "").lower()
    text = re.sub(r"\bpro[\s-]*ject\b", "project", text)
    text = re.sub(r"\b(\d+)\s*gb\b", r"\1gb", text)
    text = re.sub(r"(?<=\d)[.,](?=\d)", "", text)
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def normalized_product_terms(value: str) -> set:
    stop = {"the", "and", "for", "with", "set", "turntable", "gramofon", "wheelset", "laptop", "notebook", "phone", "smartphone", "buy", "price"}
    return {term for term in normalized_product_text(value).split() if len(term) > 1 and term not in stop}


def matches_product_query(query: str, text: str) -> bool:
    normalized_query = normalized_product_text(query)
    normalized_title = normalized_product_text(text)
    required = normalized_product_terms(query)
    if not required:
        return True
    title_terms = set(normalized_title.split())
    # Keep a chip tier such as M5 Pro distinct from a base M5 model.
    for chip, tier in re.findall(r"\b(m\d+)\s+(pro|max|ultra)\b", normalized_query):
        if not re.search(rf"\b{re.escape(chip)}\s+{re.escape(tier)}\b", normalized_title):
            return False

    def matches(term: str) -> bool:
        if term in title_terms:
            return True
        if term.isdigit():
            return any(candidate.startswith(term) and len(candidate) <= len(term) + 1 for candidate in title_terms)
        return False

    matched = {term for term in required if matches(term)}
    model_terms = {term for term in required if any(char.isdigit() for char in term)}
    if model_terms and not model_terms.issubset(matched):
        return False
    minimum = max(1, (len(required) + 1) // 2)
    return len(matched) >= minimum


def search_ceneo_candidates(query: str, limit: int = 30) -> List[Dict[str, str]]:
    """Read Ceneo's public search page and use its product links as candidates.

    Ceneo exposes an ItemList with aggregate prices, but stock and condition are
    verified separately on each linked product page before an offer is shown.
    """
    url = "https://www.ceneo.pl/;szukaj-" + quote_plus(query)
    try:
        html_text = get_page_source(url, timeout=10)
    except Exception:
        return []
    unique: Dict[str, Dict[str, Any]] = {}
    for block in jsonld_blocks(html_text):
        for item in iter_dicts(block):
            typ = item.get("@type", "")
            types = typ if isinstance(typ, list) else [typ]
            if not any(str(t).lower() == "product" for t in types):
                continue
            title = str(item.get("name") or "").strip()
            if not title or not matches_product_query(query, title):
                continue
            item_url = str(item.get("url") or item.get("@id") or "")
            parsed = urlparse(item_url)
            if parsed.hostname not in ("ceneo.pl", "www.ceneo.pl"):
                continue
            match = re.fullmatch(r"/(\d{6,})/?", parsed.path)
            if not match:
                continue
            canonical = "https://www.ceneo.pl/" + match.group(1)
            offers = item.get("offers") or {}
            if isinstance(offers, list):
                offers = offers[0] if offers else {}
            price_hint = None
            if isinstance(offers, dict):
                try:
                    price_hint = float(str(offers.get("lowPrice") or offers.get("price") or "").replace(",", "."))
                except Exception:
                    pass
            if canonical not in unique:
                unique[canonical] = {
                    "url": canonical,
                    "title": title[:240],
                    "snippet": "",
                    "country": "pl",
                    "engine": "Ceneo",
                    "price_hint": price_hint,
                }
    return sorted(unique.values(), key=lambda row: row.get("price_hint") or float("inf"))[:limit]


def locate_product(con: sqlite3.Connection, label: str, query: str, countries: List[str]) -> int:
    row = con.execute("SELECT id FROM products WHERE query=?", (query,)).fetchone()
    if row:
        con.execute("UPDATE products SET countries=? WHERE id=?", (json.dumps(countries), row["id"]))
        return int(row["id"])
    cur = con.execute("INSERT INTO products(label,query,countries,created_at) VALUES(?,?,?,?)", (label, query, json.dumps(countries), now_iso()))
    return int(cur.lastrowid)


def save_offer(con: sqlite3.Connection, product_id: int, item: Dict[str, Any]) -> None:
    con.execute("""INSERT INTO offers(product_id,url,title,source,seller,currency,price,price_pln,availability,condition,ships_to_pl,checked_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(product_id,url) DO UPDATE SET title=excluded.title,source=excluded.source,seller=excluded.seller,currency=excluded.currency,price=excluded.price,price_pln=excluded.price_pln,availability=excluded.availability,condition=excluded.condition,ships_to_pl=excluded.ships_to_pl,checked_at=excluded.checked_at""",
        (product_id, item["url"], item["title"], item.get("source", ""), item.get("seller"), item.get("currency"), item.get("price"), item.get("price_pln"), item.get("availability", "unknown"), item.get("condition", "unknown"), 1 if item.get("ships_to_pl") is True else 0 if item.get("ships_to_pl") is False else None, now_iso()))
    row = con.execute("SELECT id FROM offers WHERE product_id=? AND url=?", (product_id, item["url"])).fetchone()
    offer_id = int(row["id"])
    con.execute("INSERT INTO observations(offer_id,checked_at,price,currency,price_pln,availability,condition) VALUES(?,?,?,?,?,?,?)", (offer_id, now_iso(), item.get("price"), item.get("currency"), item.get("price_pln"), item.get("availability"), item.get("condition")))


def search_product(query: str, countries: List[str], filters: Dict[str, bool]) -> Dict[str, Any]:
    global SEARCH_STATUS
    codes = ["pl"] + [c for c in countries if c in COUNTRIES and c != "pl"]
    with SEARCH_LOCK:
        SEARCH_STATUS = {"active": True, "message": "Searching Ceneo and public web results…", "updated_at": now_iso()}
        try:
            ceneo_candidates = search_ceneo_candidates(query)
            search_data = search_with_playwright(query, codes, max_seconds=18.0)
            challenge = search_data["blocked"]
            engine = "DuckDuckGo"
            external = [row for row in search_data["results"] if matches_product_query(query, row.get("title", "") + " " + row.get("snippet", ""))]
            if challenge or not external:
                bing_data = search_with_bing(query, codes, max_seconds=18.0)
                challenge = bing_data["blocked"]
                external = [row for row in bing_data["results"] if matches_product_query(query, row.get("title", "") + " " + row.get("snippet", ""))]
                engine = "Bing"
            candidates = list(ceneo_candidates)
            seen = {row["url"] for row in candidates}
            for row in external:
                if row.get("url") not in seen:
                    candidates.append(row)
                    seen.add(row.get("url"))
            sources = []
            if ceneo_candidates: sources.append("Ceneo")
            if external: sources.append(engine)
            source_label = " + ".join(sources) or engine
            verified: List[Dict[str, Any]] = []
            unchecked = 0
            verify_deadline = time.monotonic() + 27.0
            for candidate in candidates[:12]:
                if time.monotonic() >= verify_deadline: break
                item = verify_result(candidate, timeout=3)
                if not item:
                    unchecked += 1; continue
                if item.get("price") is None or item.get("ships_to_pl") is not True:
                    unchecked += 1; continue
                item["price_pln"] = as_pln(item.get("price"), item.get("currency"))
                if item["price_pln"] is None:
                    unchecked += 1; continue
                if filters.get("availableOnly", True) and item.get("availability") != "in_stock": continue
                if filters.get("newOnly", True) and item.get("condition") != "new": continue
                if filters.get("excludeReturns", True) and item.get("returned"): continue
                verified.append(item)
                if len(verified) >= 10: break
            with db() as con:
                product_id = locate_product(con, query, query, codes)
                for item in verified: save_offer(con, product_id, item)
            verified.sort(key=lambda x: x.get("price_pln") or float("inf"))
            if verified:
                message = f"{source_label}: found {len(verified)} verified offers; {unchecked} listings could not be verified."
            elif challenge:
                message = f"No verified offers were found in the sources checked. {engine} requested human verification; this does not mean the product is unavailable."
            elif not candidates:
                message = "No relevant listings were found in the sources checked. This does not mean the product is unavailable; try a fuller product name or open a source search below."
            else:
                message = f"No listings from {source_label} passed the price, stock, condition, and delivery checks. This does not mean the product is unavailable."
            SEARCH_STATUS = {"active": False, "message": message, "updated_at": now_iso(), "blocked": challenge, "engine": source_label}
            return {"offers": verified, "checked": len(candidates), "unverified": unchecked, "message": message, "blocked": challenge, "engine": source_label, "fallback": source_links(query, codes)}
        except Exception as exc:
            SEARCH_STATUS = {"active": False, "message": "Search could not complete. Open a source search below.", "updated_at": now_iso()}
            return {"offers": [], "checked": 0, "unverified": 0, "message": str(exc), "fallback": source_links(query, codes)}
        finally:
            SEARCH_STATUS["active"] = False


def source_links(query: str, codes: List[str]) -> List[Dict[str, str]]:
    q = quote_plus(query)
    links = [{"name": "Ceneo", "url": "https://www.ceneo.pl/;szukaj-" + q}, {"name": "Allegro", "url": "https://allegro.pl/listing?string=" + q}, {"name": "Amazon.pl", "url": "https://www.amazon.pl/s?k=" + q}]
    if "de" in codes: links.append({"name": "Amazon.de", "url": "https://www.amazon.de/s?k=" + q})
    if "cz" in codes: links.append({"name": "Heureka.cz", "url": "https://www.heureka.cz/?h%5Bfraze%5D=" + q})
    if "sk" in codes: links.append({"name": "Heureka.sk", "url": "https://www.heureka.sk/?h%5Bfraze%5D=" + q})
    if "lt" in codes: links.append({"name": "Kaina24.lt", "url": "https://www.kaina24.lt/search?q=" + q})
    return links


def history_summary(con: sqlite3.Connection, offer_id: int) -> Dict[str, Any]:
    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="seconds")
    rows = con.execute("SELECT price,currency,price_pln,checked_at FROM observations WHERE offer_id=? AND checked_at>=? AND price IS NOT NULL ORDER BY checked_at", (offer_id, since)).fetchall()
    prices = [float(row["price_pln"]) for row in rows if row["price_pln"] is not None]
    avg = sum(prices) / len(prices) if prices else None
    return {"samples": len(prices), "average_30d": round(avg, 2) if avg is not None else None, "lowest_30d": round(min(prices), 2) if prices else None, "points": [{"checked_at": r["checked_at"], "price": r["price_pln"], "currency": "PLN"} for r in rows if r["price_pln"] is not None]}


def snapshot() -> Dict[str, Any]:
    with db() as con:
        products = con.execute("SELECT * FROM products WHERE favorite=1 ORDER BY id").fetchall()
        items = []
        for product in products:
            offers = con.execute("SELECT * FROM offers WHERE product_id=? ORDER BY price ASC", (product["id"],)).fetchall()
            offer_list = []
            for offer in offers:
                obj = dict(offer); obj["history"] = history_summary(con, int(offer["id"]))
                offer_list.append(obj)
            items.append({"id": product["id"], "label": product["label"], "query": product["query"], "countries": json.loads(product["countries"] or "[]"), "offers": offer_list})
    return {"watchlist": items, "search": SEARCH_STATUS, "last_check": LAST_CHECK}


def notify_mac(title: str, message: str) -> None:
    if not sys_platform_is_mac(): return
    if not (NOTIFIER_APP / "Contents" / "MacOS" / "GoodfindNotify").exists(): return
    try:
        subprocess.run(["/usr/bin/open", "-g", "-n", "-a", str(NOTIFIER_APP), "--args", title[:100], message[:180]], timeout=8, capture_output=True, check=True)
    except Exception: pass


def sys_platform_is_mac() -> bool:
    return os.uname().sysname == "Darwin"


def recheck_offer(offer: sqlite3.Row) -> Optional[Dict[str, Any]]:
    row = {"url": offer["url"], "title": offer["title"]}
    try: page = get_page_source(offer["url"], timeout=8)
    except Exception: return None
    return extract_product(page, row)


def hourly_check() -> None:
    global LAST_CHECK
    if not SCHEDULER_LOCK.acquire(blocking=False): return
    try:
        with db() as con:
            rows = con.execute("SELECT o.*,p.label AS product_label,p.query FROM offers o JOIN products p ON p.id=o.product_id WHERE p.favorite=1 ORDER BY o.id").fetchall()
        checked = 0
        for offer in rows:
            fresh = recheck_offer(offer)
            checked += 1
            if not fresh or fresh.get("price") is None: continue
            if fresh.get("availability") != "in_stock" or fresh.get("condition") != "new" or fresh.get("ships_to_pl") is not True or fresh.get("returned"):
                with db() as con:
                    con.execute("UPDATE offers SET availability=?,condition=?,ships_to_pl=?,checked_at=? WHERE id=?", (fresh.get("availability", "unknown"), fresh.get("condition", "unknown"), 1 if fresh.get("ships_to_pl") is True else 0 if fresh.get("ships_to_pl") is False else None, now_iso(), offer["id"]))
                continue
            fresh["price_pln"] = as_pln(fresh.get("price"), fresh.get("currency"))
            if fresh["price_pln"] is None: continue
            with db() as con:
                con.execute("UPDATE offers SET price=?,currency=?,price_pln=?,availability=?,condition=?,ships_to_pl=?,checked_at=? WHERE id=?", (fresh.get("price"), fresh.get("currency"), fresh.get("price_pln"), fresh.get("availability"), fresh.get("condition"), 1 if fresh.get("ships_to_pl") is True else 0 if fresh.get("ships_to_pl") is False else None, now_iso(), offer["id"]))
                con.execute("INSERT INTO observations(offer_id,checked_at,price,currency,price_pln,availability,condition) VALUES(?,?,?,?,?,?,?)", (offer["id"], now_iso(), fresh.get("price"), fresh.get("currency"), fresh.get("price_pln"), fresh.get("availability"), fresh.get("condition")))
                hist = history_summary(con, int(offer["id"]))
                avg = hist["average_30d"]
                previous = offer["price"]
                if avg is not None and fresh.get("price_pln") is not None and fresh["price_pln"] < avg and (previous is None or fresh["price"] < float(previous)):
                    notify_mac("Goodfind: price below its 30-day average", f'{offer["product_label"]}: {fresh["price_pln"]:.2f} PLN at {fresh.get("source", "store")}')
                    con.execute("UPDATE offers SET last_notified_price=? WHERE id=?", (fresh["price"], offer["id"]))
        LAST_CHECK = time.time()
    finally:
        SCHEDULER_LOCK.release()


def scheduler_loop() -> None:
    while True:
        time.sleep(30)
        if time.time() - LAST_CHECK >= 3600:
            try: hourly_check()
            except Exception: pass


class Handler(BaseHTTPRequestHandler):
    server_version = "Goodfind/0.2"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def send_json(self, payload: Dict[str, Any], status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status); self.send_header("Content-Type", "application/json; charset=utf-8"); self.send_header("Content-Length", str(len(data))); self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(data)

    def read_json(self) -> Dict[str, Any]:
        length = min(int(self.headers.get("Content-Length", "0")), 1_000_000)
        return json.loads(self.rfile.read(length).decode("utf-8")) if length else {}

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/state": self.send_json(snapshot()); return
        if path == "/api/search-status": self.send_json({"search": SEARCH_STATUS}); return
        if path in ("/", "/index.html"):
            payload = (ROOT / "index.html").read_bytes()
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(payload))); self.end_headers(); self.wfile.write(payload); return
        self.send_error(404)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try: payload = self.read_json()
        except Exception: self.send_json({"error": "Invalid request body"}, 400); return
        if path == "/api/search":
            query = str(payload.get("query", "")).strip()[:180]
            countries = [c for c in payload.get("countries", DEFAULT_COUNTRIES) if c in COUNTRIES and c != "pl"]
            filters = payload.get("filters", {})
            if not query: self.send_json({"error": "Enter a product to search."}, 400); return
            self.send_json(search_product(query, countries, filters)); return
        if path == "/api/favorite":
            query = str(payload.get("query", "")).strip()[:180]
            label = str(payload.get("label", query)).strip()[:180]
            favorite = bool(payload.get("favorite", True))
            if not query: self.send_json({"error": "Product query is required."}, 400); return
            with db() as con:
                product_id = locate_product(con, label, query, ["pl"] + [c for c in payload.get("countries", DEFAULT_COUNTRIES) if c in COUNTRIES and c != "pl"])
                con.execute("UPDATE products SET favorite=? WHERE id=?", (1 if favorite else 0, product_id))
            self.send_json(snapshot()); return
        if path == "/api/check-now":
            threading.Thread(target=hourly_check, daemon=True).start(); self.send_json({"ok": True, "message": "Checking saved listings."}); return
        self.send_error(404)


def main() -> None:
    init_db()
    threading.Thread(target=scheduler_loop, daemon=True, name="goodfind-hourly-checker").start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Goodfind is running at http://{HOST}:{PORT}")
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()


if __name__ == "__main__":
    main()
