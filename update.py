"""Collecte les jeux payants temporairement gratuits et écrit data.json."""
import html
import json
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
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
AMAZON_FEED = "https://feed.eikowagenknecht.com/lootscraper"
GOG_HOME = "https://www.gog.com/en/"
TRANSLATE = "https://api.mymemory.translated.net/get"
STORES = [("epic", "Epic"), ("gog", "GOG"), ("amazon", "Amazon"),
          ("prime gaming", "Amazon"), ("itch.io", "itch.io"),
          ("indiegala", "IndieGala"), ("stove", "Stove"), ("ubisoft", "Ubisoft"),
          ("origin", "EA"), ("steam", "Steam"), ("xbox", "Xbox"),
          ("playstation", "PlayStation"), ("switch", "Switch"),
          ("android", "Android"), ("ios", "iOS")]
FR_WORDS = set("le la les un une des du de et est dans vous votre vos pour sur avec "
               "qui que où au aux ce cette en par".split())
EN_WORDS = set("the an and of is are you your to with in for on that this it its "
               "where by from as".split())
DIAG = {}


def get_text(url, timeout=12, accept="text/html,application/xml"):
    req = Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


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
            "mobile": mobile, "prime": False}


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


def _store_hint(text):
    """Match store names as words, in the canonical STORES order."""
    text = (text or "").lower()
    return next((name for key, name in STORES
                 if re.search(r"(?<![\w])" + re.escape(key) + r"(?![\w])", text)), None)


def _store_hostname(url):
    host = (urllib.parse.urlparse(url or "").hostname or "").lower().rstrip(".")
    if not host:
        return None
    aliases = {
        "epic": ("epicgames.com",), "gog": ("gog.com",),
        "amazon": ("amazon.com", "amazon.co.uk", "gaming.amazon.com"),
        "itch.io": ("itch.io",), "indiegala": ("indiegala.com",),
        "stove": ("onstove.com", "stove.com"), "ubisoft": ("ubisoft.com",),
        "origin": ("ea.com", "origin.com"), "steam": ("steampowered.com",),
        "xbox": ("xbox.com",), "playstation": ("playstation.com",),
        "switch": ("nintendo.com",), "android": ("play.google.com",),
        "ios": ("apps.apple.com", "apple.com"),
    }
    return next((name for key, name in STORES
                 if any(host == domain or host.endswith("." + domain)
                        for domain in aliases.get(key, ()))), None)


def _store_description(text):
    names = {
        "epic": r"Epic(?:\s+Games)?\s+Store", "gog": r"GOG(?:\.com)?",
        "amazon": r"Amazon", "prime gaming": r"Prime\s+Gaming",
        "itch.io": r"itch\.io", "indiegala": r"IndieGala",
        "stove": r"Stove", "ubisoft": r"Ubisoft(?:\s+Connect)?",
        "origin": r"EA(?:\s+app)?|Origin", "steam": r"Steam",
        "xbox": r"Xbox", "playstation": r"PlayStation",
        "switch": r"Nintendo\s+Switch|Switch", "android": r"Android",
        "ios": r"iOS",
    }
    text = text or ""
    for key, store in STORES:
        label = names.get(key)
        if label and re.search(r"\b(?:on|via|from|through)\s+(?:the\s+)?(?:" + label + r")\b", text, re.I):
            return store
    return None


def from_gamerpower():
    out = []
    data = get_json(GAMERPOWER)
    for g in data if isinstance(data, list) else []:
        end = parse_date(g.get("end_date"))
        if g.get("status", "Active") != "Active" or (end and end <= NOW):
            continue
        raw = html.unescape(g["title"])
        title_hints = " ".join(re.findall(r"\(([^)]*)\)", raw))
        platforms = g.get("platforms") or ""
        url = g.get("open_giveaway_url") or g.get("gamerpower_url") or ""
        store = (_store_hint(title_hints) or _store_hint(platforms)
                 or _store_hostname(url)
                 or _store_description(g.get("description")) or "Autre")
        title = re.sub(r"\s*\([^)]*\)|\s+(key\s+)?giveaway\s*$", "", raw,
                       flags=re.I).strip()
        mobile = ("mobile" in title_hints.lower() or "-mobile-" in url
                  or (bool(re.search(r"\b(android|ios)\b", platforms, re.I))
                      and not re.search(r"\bpc\b", platforms, re.I)))
        worth = g.get("worth") or ""
        price = "" if worth in ("N/A", "$0.00") else worth
        out.append(game("GamerPower", title, store, url,
                        g.get("image") or g.get("thumbnail") or "", price, None, end,
                        clean(g.get("description")), mobile))
    return out


def from_amazon():
    """Atom feed by LootScraper; dates and description are in XHTML content."""
    root = ET.fromstring(get_text(AMAZON_FEED, 12, "application/atom+xml,application/xml"))
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for entry in root.findall("a:entry", ns):
        if not any(c.get("term") == "source:AMAZON" for c in entry.findall("a:category", ns)):
            continue
        raw_title = entry.findtext("a:title", default="", namespaces=ns)
        title = re.sub(r"^Amazon Prime \(.*?\) - ", "", raw_title).strip()
        content = entry.find("a:content", ns)
        body = ET.tostring(content, encoding="unicode") if content is not None else ""
        plain = " ".join(content.itertext()) if content is not None else ""
        end_match = re.search(r"Offer valid to:\s*([0-9-]+\s+[0-9:]+)", plain)
        if not end_match:
            continue
        end = parse_date(end_match[1].replace(" ", "T") + ":00+00:00")
        if not end or end <= NOW:
            continue
        link = next((x.get("href", "") for x in entry.findall("a:link", ns)), "")
        image = re.search(r'<[^>]*img[^>]*src="([^"]+)', body)
        desc = re.search(r"Description:</b>\s*([^<]+)", body)
        summary = clean(desc[1]) if desc else ""
        g = game("Amazon", title, "Amazon", link, image[1] if image else "", "", None, end, summary)
        g["prime"] = True
        out.append(g)
    return out


def from_gog():
    """Read the giveaway section id from the page and its matching preload state."""
    page = get_text(GOG_HOME, 18)
    section = re.search(r'<div[^>]+id="giveaway"[^>]*data-sid="([0-9a-f-]+)"', page, re.I)
    if not section:
        return []
    section_id = section[1]
    block_match = re.search(r'<div[^>]+id="giveaway"[^>]*>.*?</giveaway>', page, re.S | re.I)
    block = block_match[0] if block_match else ""
    link = re.search(r'class="giveaway__overlay-link"[^>]+href="([^"]+)', block)
    endpoint = re.search(r'"sections\.gog/v1/pages/[^"\\]*/sections/'
                         + re.escape(section_id) + r'[^"\\]*":(\{.*?\})(?=,"sections\.|\},"SectionsPreloadManagerService")',
                         page, re.S)
    state = None
    if endpoint:
        try:
            state = json.loads(endpoint[1])
        except ValueError:
            state = None
    props = ((state or {}).get("body") or {}).get("properties") or {}
    product = props.get("product") or {}
    title, slug, end = product.get("title"), product.get("slug"), parse_date(props.get("endDate"))
    if not title or not slug or not end or not link:
        raise ValueError("GOG giveaway title, link or end date missing")
    target = urllib.parse.urljoin("https://www.gog.com", html.unescape(link[1]))
    image = product.get("coverHorizontal") or ""
    if not image:
        img = re.search(r'<source[^>]+srcset="([^"]+)', block)
        image = img[1].split(",")[0].split()[0] if img else ""
    if end <= NOW:
        return []
    return [game("GOG", title, "GOG", target, image, "", None, end)]


TRANSLATION_STOP = False


def translation(text):
    """Translate in <=480-byte sentence chunks; stop after any quota response."""
    global TRANSLATION_STOP
    if not text or TRANSLATION_STOP:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    chunks, current = [], ""
    for sentence in sentences:
        if len(sentence.encode("utf-8")) > 480:
            return ""
        candidate = (current + " " + sentence).strip()
        if len(candidate.encode("utf-8")) > 480:
            if current:
                chunks.append(current)
            current = sentence
        else:
            current = candidate
    if current:
        chunks.append(current)
    translated_chunks = []
    for chunk in chunks:
        try:
            url = TRANSLATE + "?" + urllib.parse.urlencode({"q": chunk, "langpair": "en|fr"})
            result = get_json(url, 5)
        except Exception as exc:
            if getattr(exc, "code", None) == 429 or "429" in str(exc).lower():
                TRANSLATION_STOP = True
            return ""
        translated = clean((result.get("responseData") or {}).get("translatedText", ""))
        status = result.get("responseStatus")
        if status == 429 or (isinstance(status, int) and status >= 400):
            TRANSLATION_STOP = True
            return ""
        if "MYMEMORY WARNING" in translated.upper():
            TRANSLATION_STOP = True
            return ""
        if not translated or translated.lower() == chunk.lower() or "QUERY LENGTH LIMIT" in translated.upper():
            return ""
        translated_chunks.append(translated)
    return " ".join(translated_chunks)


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


def add_summaries(games, old, cache):
    used = set()
    for g in games:
        src = g.get("summary", "")
        if src and g.get("summary_lang") == "fr":
            continue
        steam_text = ""
        steam_key = "steam|" + g["title"]
        # Check Steam first for a French version, caching even a normal not-found result.
        try:
            if steam_key in cache:
                steam_text = cache[steam_key]
                used.add(steam_key)
            else:
                steam_text = steam_summary(g)
                cache[steam_key] = steam_text
                used.add(steam_key)
            if steam_text and language(steam_text) == "fr":
                g["summary"], g["summary_lang"] = steam_text, "fr"
                g.pop("summary_auto", None)
                continue
        except Exception as e:
            print(f"Résumé Steam de {g['title']} : {type(e).__name__}: {e}")
        translation_source = src or steam_text
        if not translation_source:
            g["summary"] = ""
            g["summary_lang"] = ""
            continue
        if translation_source in cache:
            used.add(translation_source)
            translated = cache[translation_source]
        else:
            try:
                translated = translation(translation_source)
                if translated:
                    cache[translation_source] = translated
                    used.add(translation_source)
            except Exception as e:
                print(f"Traduction de {g['title']} : {type(e).__name__}: {e}")
                translated = ""
        if translated:
            g["summary"], g["summary_lang"], g["summary_auto"] = translated, "fr", True
        else:
            g["summary"], g["summary_lang"] = translation_source, "en"
            g.pop("summary_auto", None)
    for key in list(cache):
        if key not in used:
            del cache[key]


def main():
    try:
        previous = json.loads(OUT.read_text(encoding="utf-8"))
        old = previous["games"]
        cache = previous.get("translations", {})
    except (OSError, ValueError, KeyError):
        old = []
        cache = {}
    collected, errors, counts = [], [], {}
    for name, fetch in (("Epic", from_epic), ("Steam", from_steam),
                        ("Amazon", from_amazon), ("GOG", from_gog),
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
            if g.get("prime"):
                kept["prime"] = True
            if not kept.get("summary"):
                kept["summary"] = g.get("summary", "")
                kept["summary_lang"] = g.get("summary_lang", "")
        else:
            games[key] = g
    games = list(games.values())
    add_summaries(games, old, cache)
    OUT.write_text(json.dumps({"updated": NOW.isoformat(), "errors": errors,
                               "counts": counts, "diag": DIAG, "translations": cache, "games": games},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    if len(errors) == 5:
        raise SystemExit("Toutes les sources ont échoué")


if __name__ == "__main__":
    main()
