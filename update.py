"""Collecte les jeux payants temporairement gratuits et écrit data.json."""
import html
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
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
FR_WORDS = set("le la les un une des du de et est dans vous votre vos pour sur avec "
               "qui que où au aux ce cette en par".split())
EN_WORDS = set("the an and of is are you your to with in for on that this it its "
               "where by from as".split())
DIAG = {}


def get_json(url, timeout=30):
    req = Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def parse_date(s):
    if not s or s == "N/A":
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def clean(s):
    text = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    return re.sub(r"\s+", " ", text).strip()


def norm(s):
    return re.sub(r"[\W_]+", "", s.lower())


def language(text):
    """Les boutiques renvoient l'anglais quand la fiche n'est pas traduite."""
    words = re.findall(r"[^\W\d_]+", text.lower())
    french = sum(w in FR_WORDS for w in words)
    english = sum(w in EN_WORDS for w in words)
    return "fr" if french > english else "en"


def game(source, title, store, url, image, price, start=None, end=None,
         summary="", mobile=False):
    return {"source": source, "title": title, "store": store, "url": url,
            "image": image, "price": price,
            "start": start.isoformat() if start else None,
            "end": end.isoformat() if end else None,
            "summary": summary, "summary_lang": language(summary) if summary else "",
            "mobile": mobile}


def from_epic():
    out = []
    elements = get_json(EPIC)["data"]["Catalog"]["searchStore"]["elements"]
    DIAG["Epic"] = []
    for g in elements:
        total = (g.get("price") or {}).get("totalPrice") or {}
        promos = g.get("promotions") or {}
        groups = ((promos.get("promotionalOffers") or [])
                  + (promos.get("upcomingPromotionalOffers") or []))
        raw = [o for group in groups for o in group.get("promotionalOffers") or []]
        DIAG["Epic"].append({
            "title": g.get("title"), "type": g.get("offerType"),
            "original": total.get("originalPrice"),
            "discount": total.get("discountPrice"),
            "offers": [[o.get("startDate"), o.get("endDate"),
                        (o.get("discountSetting") or {}).get("discountPercentage")]
                       for o in raw]})
        if g.get("offerType") in ("DLC", "ADD_ON"):
            continue
        # Epic annonce parfois un prix d'origine de 0 pour un jeu payant offert :
        # c'est la promotion datée à 0 % du prix qui prouve l'offre temporaire.
        original = total.get("originalPrice") or 0
        offers = []
        for o in raw:
            start, end = parse_date(o.get("startDate")), parse_date(o.get("endDate"))
            if not (start and end and end > NOW):
                continue
            percent = (o.get("discountSetting") or {}).get("discountPercentage")
            if percent == 0 or (original and start <= NOW
                                and total.get("discountPrice") == 0):
                offers.append((start, end))
        if not offers:
            continue
        start, end = min(offers)
        maps = (((g.get("catalogNs") or {}).get("mappings") or [])
                + (g.get("offerMappings") or []))
        slug = next((m["pageSlug"] for m in maps if m.get("pageSlug")), None)
        slug = slug or (g.get("productSlug") or "").replace("/home", "")
        url = (f"https://store.epicgames.com/fr/p/{slug}" if slug and slug != "[]"
               else "https://store.epicgames.com/fr/free-games")
        images = {i.get("type"): i.get("url") for i in g.get("keyImages") or []}
        image = (images.get("OfferImageWide") or images.get("DieselStoreFrontWide")
                 or images.get("Thumbnail") or next(iter(images.values()), ""))
        price = ((total.get("fmtPrice") or {}).get("originalPrice") or ""
                 if original else "")
        summary = clean(g.get("description"))
        if len(summary) < 30:
            summary = ""
        out.append(game("Epic", g["title"], "Epic", url, image, price, start, end,
                        summary))
    return out


def from_steam():
    out = []
    page = get_json(STEAM)["results_html"]
    rows = re.findall(r"<a\b[^>]*search_result_row.*?</a>", page, re.S)
    DIAG["Steam"] = {"html": len(page), "rows": len(rows), "ignored": []}
    for row in rows:
        app = re.search(r'data-ds-appid="(\d+)', row)
        title = re.search(r'<span class="title">(.*?)</span>', row, re.S)
        if not app or not title or not re.search(r'data-discount="100"|>-100%<', row):
            if len(DIAG["Steam"]["ignored"]) < 3:
                DIAG["Steam"]["ignored"].append(row[:2500])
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
        url = g.get("open_giveaway_url") or g.get("gamerpower_url") or ""
        mobile = ("mobile" in hints or "-mobile-" in url
                  or (bool(re.search(r"\b(android|ios)\b", platforms))
                      and not re.search(r"\bpc\b", platforms)))
        worth = g.get("worth") or ""
        price = "" if worth in ("N/A", "$0.00") else worth
        out.append(game("GamerPower", title, store, url,
                        g.get("image") or g.get("thumbnail") or "", price, None, end,
                        clean(g.get("description")), mobile))
    return out


def steam_summary(g):
    """Résumé de la fiche Steam portant exactement le même titre."""
    app = re.search(r"steampowered\.com/app/(\d+)", g["url"])
    app = app[1] if app else None
    if not app:
        found = get_json("https://store.steampowered.com/api/storesearch/?cc=FR&l=french"
                         f"&term={quote(g['title'])}", 10)
        app = next((i["id"] for i in found.get("items") or []
                    if norm(i.get("name") or "") == norm(g["title"])), None)
    if not app:
        return ""
    info = get_json("https://store.steampowered.com/api/appdetails?cc=FR&l=french"
                    f"&filters=basic&appids={app}", 10) or {}
    data = (info.get(str(app)) or {}).get("data") or {}
    return clean(data.get("short_description"))


def add_summaries(games, old):
    known = {norm(g["title"]): g["summary"] for g in old
             if g.get("summary") and language(g["summary"]) == "fr"}
    failures = 0
    for g in games:
        if g.get("summary") and g.get("summary_lang") == "fr":
            continue
        text = known.get(norm(g["title"]), "")
        if not text and failures < 3:
            try:
                text = steam_summary(g)
                failures = 0
            except Exception as e:  # un résumé manquant n'est pas bloquant
                print(f"Résumé de {g['title']} : {type(e).__name__}: {e}")
                failures += 1
            time.sleep(0.5)
        if text:
            g["summary"], g["summary_lang"] = text, language(text)


def main():
    try:
        old = json.loads(OUT.read_text(encoding="utf-8"))["games"]
    except (OSError, ValueError, KeyError):
        old = []
    collected, errors, counts = [], [], {}
    for name, fetch in (("Epic", from_epic), ("Steam", from_steam),
                        ("GamerPower", from_gamerpower)):
        try:
            found = fetch()
            counts[name] = len(found)
            print(f"{name} : {len(found)} offre(s)")
        except Exception as e:  # une source en panne ne doit pas bloquer les autres
            print(f"{name} : ERREUR {type(e).__name__}: {e}")
            errors.append(name)
            DIAG[name + "_erreur"] = f"{type(e).__name__}: {e}"
            found = [g for g in old if g["source"] == name
                     and (not g["end"] or parse_date(g["end"]) > NOW)]
        collected += found
    games = {}
    for g in collected:
        key = (norm(g["title"]) or g["title"], g["store"], bool(g.get("mobile")))
        if key in games:
            kept = games[key]
            for field in ("end", "price", "image"):
                kept[field] = kept[field] or g[field]
            if not kept.get("summary"):
                kept["summary"] = g.get("summary", "")
                kept["summary_lang"] = g.get("summary_lang", "")
        else:
            games[key] = g
    games = list(games.values())
    add_summaries(games, old)
    OUT.write_text(json.dumps({"updated": NOW.isoformat(), "errors": errors,
                               "counts": counts, "diag": DIAG, "games": games},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    if len(errors) == 3:
        raise SystemExit("Toutes les sources ont échoué")


if __name__ == "__main__":
    main()
