"""
Pokemon Center new-TCG-product alert -> Discord.

Pokemon Center publishes a public product sitemap (a list of every product
page) for search engines and other automated readers. This script checks it
every few minutes and pings Discord, with a clickable link, when a TCG product
page appears that wasn't listed before. New pages are often added before a
product goes on sale.

It asks "has it changed?" first, so the full list (about 26 MB) only downloads
when Pokemon Center actually updates it.

It does NOT check stock or prices: Pokemon Center's product pages are behind
a bot check, and this script doesn't try to get past it.

Usage:
  py pkc_alert.py           run until you close it
  py pkc_alert.py --once    one check: print the TCG products and links, then exit
  py pkc_alert.py --test    send one test message to Discord
  py pkc_alert.py --check   one real check, then exit (used by GitHub Actions)

The webhook comes from config.json, or from the DISCORD_WEBHOOK_URL
environment variable if that is set.
"""

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_FILE = HERE / "config.json"
STATE_FILE = HERE / "pkc_state.json"
SITEMAP = "https://www.pokemoncenter.com/sitemaps/products.xml"
MIN_INTERVAL_MINUTES = 5
EMBED_COLOR = 0xE3350D  # Poke Ball red
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                         "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"}

DEFAULTS = {
    "discord_webhook_url": "",
    "mention": "@everyone",
    "check_every_minutes": 10,
    "region": "us",
    # Only these product types: Elite Trainer Boxes, booster (display) boxes, booster bundles
    "tcg_words": ["elite-trainer-box", "booster-display-box", "booster-box", "booster-bundle"],
}


# ---------- config / state ----------

def load_config():
    cfg = dict(DEFAULTS)
    if CONFIG_FILE.exists():
        cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    if os.environ.get("DISCORD_WEBHOOK_URL"):
        cfg["discord_webhook_url"] = os.environ["DISCORD_WEBHOOK_URL"]
    if "PKC_MENTION" in os.environ:
        cfg["mention"] = os.environ["PKC_MENTION"]
    cfg["check_every_minutes"] = max(MIN_INTERVAL_MINUTES, float(cfg["check_every_minutes"]))
    return cfg


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"seen": {}, "etag": None, "last_modified": None}


def save_state(state):
    STATE_FILE.write_text(json.dumps(state, indent=1), encoding="utf-8")


# ---------- discord ----------

def post_discord(cfg, payload):
    url = cfg.get("discord_webhook_url", "")
    if not url.startswith("https://") or "PASTE" in url:
        print("          (no webhook set, so nothing was sent)")
        return
    payload["allowed_mentions"] = {"parse": ["everyone", "users", "roles"]}
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST", headers={
        "Content-Type": "application/json",
        "User-Agent": "PokemonCenterTCGAlert (personal webhook, 1.0)",
    })
    for _ in range(3):
        try:
            urllib.request.urlopen(req, timeout=15)
            return
        except urllib.error.HTTPError as e:
            if e.code == 429:  # Discord rate limit
                time.sleep(float(e.headers.get("Retry-After", 2)))
                continue
            print(f"          Discord error {e.code}: {e.read()[:200]!r}")
            return
        except Exception as e:  # network hiccup
            print(f"          Discord send failed: {e}")
            time.sleep(2)


def say(cfg, text, ping=False):
    """Plain text message."""
    if ping and cfg.get("mention"):
        text = f"{cfg['mention']} {text}"
    print(f"[{datetime.now():%H:%M:%S}] DISCORD: {text}")
    post_discord(cfg, {"content": text[:1990]})


def announce_products(cfg, items):
    """One clickable card per product: the title is the link. Discord allows 10 cards per message."""
    for start in range(0, len(items), 10):
        chunk = items[start:start + 10]
        header = (f"🃏 **New TCG product on Pokémon Center!**" if len(items) == 1
                  else f"🃏 **{len(items)} new TCG products on Pokémon Center!**")
        if start:
            header = "🃏 (continued)"
        if cfg.get("mention"):
            header = f"{cfg['mention']} {header}"
        embeds = [{
            "title": i["name"][:256],
            "url": i["url"],
            "description": f"[Open on Pokémon Center]({i['url']})",
            "color": EMBED_COLOR,
        } for i in chunk]
        print(f"[{datetime.now():%H:%M:%S}] DISCORD: {header}")
        for i in chunk:
            print(f"          {i['name']}\n          {i['url']}")
        post_discord(cfg, {"content": header, "embeds": embeds})


# ---------- pokemon center ----------

def fetch_sitemap(state):
    """Returns the sitemap text, or None if it hasn't changed since last time."""
    headers = dict(HEADERS)
    if state.get("etag"):
        headers["If-None-Match"] = state["etag"]
    if state.get("last_modified"):
        headers["If-Modified-Since"] = state["last_modified"]
    try:
        r = urllib.request.urlopen(urllib.request.Request(SITEMAP, headers=headers), timeout=120)
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return None
        raise
    body = r.read().decode("utf-8", "replace")
    if "<urlset" not in body:
        raise RuntimeError("Pokémon Center sent something that isn't the sitemap (blocked or changed?)")
    state["etag"] = r.headers.get("ETag")
    state["last_modified"] = r.headers.get("Last-Modified")
    return body


def tcg_products(xml, cfg):
    """{product_id: {name, url}} for TCG products in the chosen region."""
    region = cfg["region"].strip("/").lower()
    prefix = "https://www.pokemoncenter.com/" + ("" if region in ("", "us") else region + "/") + "product/"
    words = [w.lower() for w in cfg["tcg_words"]]
    out = {}
    for url in re.findall(r"<loc>([^<]+)</loc>", xml):
        if not url.startswith(prefix):
            continue
        rest = url[len(prefix):].split("/")
        if len(rest) < 2:
            continue
        pid, slug = rest[0], rest[1].lower()
        if any(w in slug for w in words):
            name = " ".join(w.capitalize() for w in slug.split("-") if w)
            name = name.replace("Pokemon", "Pokémon").replace("Tcg", "TCG")
            out[pid] = {"name": name, "url": url}
    return out


def check(cfg, state, once=False):
    xml = fetch_sitemap({} if once else state)
    if xml is None:
        return "unchanged"
    found = tcg_products(xml, cfg)

    if once:
        for item in sorted(found.values(), key=lambda i: i["name"]):
            print(f"  {item['name']}\n    {item['url']}")
        print(f"{len(found)} TCG product page(s) for region '{cfg['region']}'.")
        return "once"

    seen = state["seen"]
    first_run = not seen
    new = [] if first_run else [item for pid, item in found.items() if pid not in seen]

    if first_run:
        say(cfg, f"✅ Pokémon Center TCG alert is running. Watching {len(found)} TCG product "
                 f"page(s); you'll get a link when a new one appears. Checking every "
                 f"{cfg['check_every_minutes']:g} min.")
    elif new:
        announce_products(cfg, new)

    now = datetime.now().isoformat(timespec="seconds")
    for pid in found:
        seen.setdefault(pid, now)
    return f"{len(found)} TCG products, {len(new)} new"


def main():
    cfg = load_config()
    args = set(sys.argv[1:])

    if "--test" in args:
        announce_products(cfg, [{
            "name": "Test: if you can click this, links work",
            "url": "https://www.pokemoncenter.com/category/trading-card-game",
        }])
        return

    once = "--once" in args          # print only, no Discord, no saving
    single = "--check" in args       # one real check, save, exit (for GitHub Actions)
    if single and not cfg["discord_webhook_url"].startswith("https://"):
        sys.exit("No Discord webhook: add the DISCORD_WEBHOOK_URL secret on GitHub.")
    state = load_state()

    while True:
        try:
            result = check(cfg, state, once)
            state["fails"] = 0
            print(f"[{datetime.now():%H:%M:%S}] Pokémon Center: {result}")
        except Exception as e:
            state["fails"] = state.get("fails", 0) + 1
            print(f"[{datetime.now():%H:%M:%S}] check failed ({state['fails']}): {e}")
            if state["fails"] == 3:
                say(cfg, f"⚠️ Pokémon Center TCG alert: the last 3 checks failed ({e}). "
                         "It keeps trying, but alerts may be missed.")
        if once:
            return
        save_state(state)
        if single:
            return
        time.sleep(cfg["check_every_minutes"] * 60)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")
