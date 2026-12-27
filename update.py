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
    # Epic sometimes leaves the free-games tile's title/image as a mystery
    # placeholder in one locale after reveal. Consult independent locales and
    # merge only product metadata for the matching offer; retain local pricing
    # and promotion dates from the requested FR catalog.
    localized = {}
    def is_mystery(item):
        title = item.get("title") or ""
        slug = item.get("urlSlug") or ""
        return bool(re.search(r"\bmystery\s+game\b|jeu\s+myst[eè]re|spiel\s+geheimnis|gioco\s+misterioso|juego\s+misterioso", title, re.I)
                    or re.search(r"mysterygame\d*", slug, re.I))
    if any(is_mystery(item) for item in elements):
        for locale in ("en-US", "de-DE", "es-ES", "it-IT"):
            try:
                url = EPIC.replace("locale=fr&", f"locale={locale}&")
                for candidate in get_json(url)["data"]["Catalog"]["searchStore"]["elements"]:
                    key = candidate.get("urlSlug") or candidate.get("id")
                    localized[key] = candidate
            except Exception as exc:
                print(f"Epic secours {locale} : {type(exc).__name__}: {exc}")
    DIAG["Epic"] = []
    for g in elements:
        if is_mystery(g):
            key = g.get("urlSlug") or g.get("id")
            alt = localized.get(key)
            if alt and not is_mystery(alt):
                # The offer identity/date remain those of the French response.
                # The fields below are the actual game's public metadata.
                for field in ("title", "description", "keyImages", "productSlug",
                              "catalogNs", "offerMappings"):
                    if alt.get(field):
                        g[field] = alt[field]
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
        # Keep short but genuine catalog descriptions (Epic sometimes gives
        # only the revealed product name); discard empty/placeholder blurbs.
        if not summary or is_mystery(g):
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
    """Read GOG's current giveaway from server-rendered markup and embedded page state."""
    page = get_text(GOG_HOME, 25)
    section = re.search(r'<div\b[^>]*\bid=["\']giveaway["\'][^>]*>', page, re.I)
    if not section:
        DIAG["GOG"] = {"http": 200, "giveaway": False,
                       "reason": "La page GOG répond mais ne publie pas de bloc giveaway actif."}
        return []

    # Extract attributes without depending on their order or Angular's generated attrs.
    tag = section[0]
    sid_m = re.search(r'\bdata-sid=["\']([^"\']+)', tag, re.I)
    section_id = sid_m.group(1) if sid_m else ""
    block = page[section.start():section.start() + 30000]
    link_m = re.search(r'<a\b[^>]*class=["\'][^"\']*giveaway__overlay-link[^"\']*["\'][^>]*href=["\']([^"\']+)', block, re.I)
    if not link_m:
        link_m = re.search(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*class=["\'][^"\']*giveaway__overlay-link', block, re.I)

    # Modern GOG embeds sections.gog/v1/... JSON in gogcom-store-state.
    state = None
    script = re.search(r'<script\b[^>]*id=["\']gogcom-store-state["\'][^>]*>(.*?)</script\s*>', page, re.I | re.S)
    if script:
        try:
            state = json.loads(html.unescape(script.group(1)))
        except (ValueError, TypeError):
            state = None
    if state is None:
        # Fallback for escaped/partial state snippets in older page variants.
        state_match = re.search(r'<script[^>]*>(.*?)</script\s*>', page, re.I | re.S)
        if state_match:
            raw = state_match.group(1)
            for marker in ("sections.gog/v1/",):
                if marker in raw:
                    state = raw
                    break

    section_data = {}
    if isinstance(state, dict):
        for key, value in state.items():
            if isinstance(key, str) and "sections.gog/" in key and "/sections/" in key and (not section_id or section_id in key):
                section_data = value.get("body") or {}
                break
    elif isinstance(state, str) and section_id:
        # Handle embedded endpoint object by balancing braces, rather than a greedy regex.
        marker = re.search(r'"(sections\.gog/[^"\\]*?/sections/' + re.escape(section_id) + r'[^"\\]*)"\s*:\s*', state)
        if marker:
            pos = state.find("{", marker.end())
            depth, quoted, escaped, finish = 0, False, False, None
            for j in range(pos, len(state)):
                ch = state[j]
                if quoted:
                    if escaped: escaped = False
                    elif ch == "\\": escaped = True
                    elif ch == '"': quoted = False
                elif ch == '"': quoted = True
                elif ch == "{": depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        finish = j + 1; break
            if finish:
                try:
                    section_data = (json.loads(state[pos:finish]).get("body") or {})
                except ValueError:
                    pass

    props = section_data.get("properties") or {}
    product = props.get("product") or {}
    title = clean(product.get("title") or "")
    slug = clean(product.get("slug") or "")
    link = html.unescape(link_m.group(1)) if link_m else ""
    # Fallbacks if GOG omits section state: use overlay link and human-readable image alt.
    if not title:
        alt_m = re.search(r'<img\b[^>]*alt=["\']([^"\']+?)(?:\s+giveaway)?["\']', block, re.I)
        title = clean(alt_m.group(1)) if alt_m else ""
    if not link and slug:
        link = "/en/game/" + urllib.parse.quote(slug)
    if not title and link:
        slug_fallback = urllib.parse.urlparse(link).path.rstrip("/").split("/")[-1]
        title = re.sub(r"[_-]+", " ", slug_fallback).title()
    if not title or not link:
        raise ValueError("GOG annonce un bloc giveaway mais sa fiche ou son lien est illisible")
    target = urllib.parse.urljoin("https://www.gog.com", link)

    image = product.get("coverHorizontal") or product.get("coverVertical") or ""
    if not image:
        sources = re.findall(r'<source\b[^>]*srcset=["\']([^"\']+)', block, re.I)
        for srcset in sources:
            candidate = srcset.split(",", 1)[0].strip().split()[0]
            if candidate.startswith("http"):
                image = html.unescape(candidate)
                break
    end = parse_date(props.get("endDate"))
    DIAG["GOG"] = {"http": 200, "giveaway": True, "title": title,
                   "end": end.isoformat() if end else None,
                   "end_date_available": end is not None}
    # A missing end date is not a source failure; only suppress a known-expired offer.
    if end and end <= NOW:
        return []
    return [game("GOG", title, "GOG", target, image, "", None, end)]


def translation(text):
    """Translate with retries and independent providers; never cache source text as French."""
    if not text:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    chunks, current = [], ""
    for sentence in sentences:
        # Google accepts longer queries; splitting also keeps MyMemory under quota limits.
        words = sentence.split()
        while len(sentence.encode("utf-8")) > 430 and len(words) > 1:
            part, rest = [], []
            for word in words:
                target = part if sum(len(w.encode("utf-8")) + 1 for w in part) < 380 else rest
                target.append(word)
            chunks.append(" ".join(part)); sentence = " ".join(rest); words = rest
        candidate = (current + " " + sentence).strip()
        if current and len(candidate.encode("utf-8")) > 430:
            chunks.append(current); current = sentence
        else:
            current = candidate
    if current:
        chunks.append(current)
    result = []
    for chunk in chunks:
        translated = ""
        for attempt in range(3):
            try:
                url = TRANSLATE + "?" + urllib.parse.urlencode({"q": chunk, "langpair": "en|fr"})
                data = get_json(url, 12)
                status = data.get("responseStatus")
                candidate = clean((data.get("responseData") or {}).get("translatedText", ""))
                if status == 200 and candidate and "MYMEMORY WARNING" not in candidate.upper() and "QUERY LENGTH LIMIT" not in candidate.upper() and candidate.lower() != chunk.lower():
                    translated = candidate
                    break
                if status != 429 and not data.get("quotaFinished"):
                    break
            except Exception as exc:
                if getattr(exc, "code", None) not in (429, 500, 502, 503, 504) and not isinstance(exc, TimeoutError):
                    break
            time.sleep(1.0 * (attempt + 1))
        if not translated:
            # Public Google Translate endpoint is an independent fallback to MyMemory.
            for attempt in range(2):
                try:
                    data = get_json("https://translate.googleapis.com/translate_a/single?" +
                        urllib.parse.urlencode({"client": "gtx", "sl": "en", "tl": "fr", "dt": "t", "q": chunk}), 15)
                    translated = clean("".join(part[0] for part in data[0] if part and part[0]))
                    if translated and translated.lower() != chunk.lower():
                        break
                    translated = ""
                except Exception:
                    translated = ""
                time.sleep(attempt + 1)
        if not translated:
            return ""
        result.append(translated)
    return " ".join(result).strip()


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
    """The UI only receives French summaries. Failed lookups remain retryable."""
    old_by_key = {(norm(g.get("title", "")), g.get("store"), bool(g.get("mobile"))): g for g in old}
    saved = {}
    for g in games:
        src = g.get("summary", "")
        if src and g.get("summary_lang") == "fr":
            g["summary_lang"] = "fr"
            g.pop("summary_auto", None)
            continue
        steam_key = "steam|" + g["title"]
        steam_text = cache.get(steam_key, "")
        if not steam_text:
            try:
                steam_text = steam_summary(g)
            except Exception as exc:
                print(f"Résumé Steam de {g['title']} : {type(exc).__name__}: {exc}")
        if steam_text and language(steam_text) == "fr":
            saved[steam_key] = steam_text
            g["summary"], g["summary_lang"] = steam_text, "fr"
            g.pop("summary_auto", None)
            continue
        source = src or steam_text
        if not source:
            previous = old_by_key.get((norm(g.get("title", "")), g.get("store"), bool(g.get("mobile"))), {})
            prior = previous.get("summary", "")
            if prior and previous.get("summary_lang") == "fr":
                g["summary"], g["summary_lang"] = prior, "fr"
            else:
                g["summary"], g["summary_lang"] = "", ""
            continue
        cache_key = "fr-v2|" + __import__("hashlib").sha256(source.encode("utf-8")).hexdigest()
        translated = cache.get(cache_key, "")
        if not translated and source in cache and isinstance(cache[source], str) and language(cache[source]) == "fr":
            translated = cache[source]
        if not translated or language(translated) != "fr":
            try:
                translated = translation(source)
            except Exception as exc:
                print(f"Traduction de {g['title']} : {type(exc).__name__}: {exc}")
                translated = ""
        if translated and language(translated) == "fr":
            g["summary"], g["summary_lang"], g["summary_auto"] = translated, "fr", True
            saved[cache_key] = translated
        else:
            # Do not leak English or preserve a failed/negative cache entry.
            g["summary"], g["summary_lang"] = "", ""
            g.pop("summary_auto", None)
    cache.clear()
    cache.update(saved)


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
