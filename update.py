"""Collecte les jeux payants temporairement gratuits et écrit data.json."""
import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

OUT = Path(__file__).with_name("data.json")
NOW = datetime.now(timezone.utc)
UA = "Mozilla/5.0 (X11; Linux x86_64) JeuxGratuitsPerso/1.0"
EPIC = ("https://store-site-backend-static.ak.epicgames.com/"
        "freeGamesPromotions?locale=fr&country=FR&allowCountries=FR")
STEAM = ("https://store.steampowered.com/search/results/?query=&start=0&count=100"
         "&maxprice=free&specials=1&category1=998&infinite=1&cc=fr&l=french")
GAMERPOWER = "https://www.gamerpower.com/api/giveaways?type=game"
STORES = [("epic", "Epic"), ("gog", "GOG"), ("amazon", "Amazon"),
          ("prime gaming", "Amazon"), ("itch", "itch.io"), ("ubisoft", "Ubisoft"),
          ("origin", "EA"), ("steam", "Steam"), ("xbox", "Xbox"),
          ("playstation", "PlayStation"), ("switch", "Switch"),
          ("android", "Android"), ("ios", "iOS")]


def get_json(url):
    req = Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def parse_date(s):
    if not s or s == "N/A":
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def game(source, title, store, url, image, price, start=None, end=None):
    return {"source": source, "title": title, "store": store, "url": url,
            "image": image, "price": price,
            "start": start.isoformat() if start else None,
            "end": end.isoformat() if end else None}


def from_epic():
    out = []
    for g in get_json(EPIC)["data"]["Catalog"]["searchStore"]["elements"]:
        total = (g.get("price") or {}).get("totalPrice") or {}
        if not total.get("originalPrice") or g.get("offerType") in ("DLC", "ADD_ON"):
            continue
        promos = g.get("promotions") or {}
        groups = ((promos.get("promotionalOffers") or [])
                  + (promos.get("upcomingPromotionalOffers") or []))
        offers = []
        for group in groups:
            for o in group.get("promotionalOffers") or []:
                start, end = parse_date(o.get("startDate")), parse_date(o.get("endDate"))
                if ((o.get("discountSetting") or {}).get("discountPercentage") == 0
                        and start and end and end > NOW):
                    offers.append((start, end))
        if not offers:
            continue
        start, end = min(offers)
        maps = (((g.get("catalogNs") or {}).get("mappings") or [])
                + (g.get("offerMappings") or []))
        slug = next((m["pageSlug"] for m in maps if m.get("pageSlug")), None)
        slug = slug or (g.get("productSlug") or "").replace("/home", "")
        url = (f"https://store.epicgames.com/fr/p/{slug}" if slug
               else "https://store.epicgames.com/fr/free-games")
        images = {i.get("type"): i.get("url") for i in g.get("keyImages") or []}
        image = (images.get("OfferImageWide") or images.get("DieselStoreFrontWide")
                 or images.get("Thumbnail") or next(iter(images.values()), ""))
        price = (total.get("fmtPrice") or {}).get("originalPrice") or ""
        out.append(game("Epic", g["title"], "Epic", url, image, price, start, end))
    return out


def from_steam():
    out = []
    page = get_json(STEAM)["results_html"]
    for row in re.findall(r"<a\b[^>]*search_result_row.*?</a>", page, re.S):
        app = re.search(r'data-ds-appid="(\d+)', row)
        title = re.search(r'<span class="title">(.*?)</span>', row, re.S)
        if not app or not title or not re.search(r'data-discount="100"|>-100%<', row):
            continue
        price = re.search(r'discount_original_price">(.*?)<', row, re.S)
        image = re.search(r'<img[^>]*src="([^"]+)', row)
        out.append(game("Steam", html.unescape(title[1]).strip(), "Steam",
                        f"https://store.steampowered.com/app/{app[1]}/",
                        html.unescape(image[1]) if image else "",
                        html.unescape(price[1]).strip() if price else ""))
    return out


def from_gamerpower():
    out = []
    data = get_json(GAMERPOWER)
    for g in data if isinstance(data, list) else []:
        end = parse_date(g.get("end_date"))
        if g.get("status", "Active") != "Active" or (end and end <= NOW):
            continue
        raw = html.unescape(g["title"])
        hints = " ".join(re.findall(r"\(([^)]*)\)", raw)).lower()
        platforms = (g.get("platforms") or "").lower()
        store = next((name for text in (hints, platforms)
                      for key, name in STORES if key in text), "Autre")
        title = re.sub(r"\s*\([^)]*\)|\s+(key\s+)?giveaway\s*$", "", raw,
                       flags=re.I).strip()
        worth = g.get("worth") or ""
        price = "" if worth in ("N/A", "$0.00") else worth
        out.append(game("GamerPower", title, store,
                        g.get("open_giveaway_url") or g.get("gamerpower_url") or "",
                        g.get("image") or g.get("thumbnail") or "", price, None, end))
    return out


def main():
    try:
        old = json.loads(OUT.read_text(encoding="utf-8"))["games"]
    except (OSError, ValueError, KeyError):
        old = []
    collected, errors = [], []
    for name, fetch in (("Epic", from_epic), ("Steam", from_steam),
                        ("GamerPower", from_gamerpower)):
        try:
            found = fetch()
            print(f"{name} : {len(found)} offre(s)")
        except Exception as e:  # une source en panne ne doit pas bloquer les autres
            print(f"{name} : ERREUR {type(e).__name__}: {e}")
            errors.append(name)
            found = [g for g in old if g["source"] == name
                     and (not g["end"] or parse_date(g["end"]) > NOW)]
        collected += found
    games = {}
    for g in collected:
        key = (re.sub(r"\W+", "", g["title"].lower()), g["store"])
        if key in games:
            for field in ("end", "price", "image"):
                games[key][field] = games[key][field] or g[field]
        else:
            games[key] = g
    OUT.write_text(json.dumps({"updated": NOW.isoformat(), "errors": errors,
                               "games": list(games.values())},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    if len(errors) == 3:
        raise SystemExit("Toutes les sources ont échoué")


if __name__ == "__main__":
    main()
