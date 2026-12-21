#!/usr/bin/env python3
"""Hourly data refresh for the Ферибот Тасос app (runs on GitHub Actions, no AI).

Collects:
- Greek news headlines (Google News RSS, Greek) and flags possible sailing bans
  for Keramoti-Limenas and Kavala-Skala Prinos by keywords.
- Official weather warnings for East Makedonia (Kavala and Thassos) from Meteoalarm.
- Departure times from go-thassos.gr, to notice timetable changes.
Writes data.json next to index.html.
"""
import json, re, sys, urllib.request, urllib.parse, xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from html import unescape

UA = {"User-Agent": "Mozilla/5.0 (ferry-thassos personal app)"}
NOW = datetime.now(timezone.utc)

def get(url, timeout=25):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")

# ---------- 1. Greek news and sailing-ban detection ----------
QUERIES = [
    "απαγορευτικό απόπλου when:1d",
    "Θάσος πλοία when:2d",
    "Κεραμωτή when:3d",
    "Θάσος δρομολόγια when:3d",
    "Καβάλα Πρίνος πλοίο when:3d",
]
PORTS = re.compile(r"Κεραμωτ|Θάσ|Θασ|Πρίνο|Καβάλα|Καβάλας", re.I)
LINE_K = re.compile(r"Κεραμωτ|Θάσ|Θασ|Λιμένα", re.I)
LINE_P = re.compile(r"Πρίνο|Καβάλα|Καβάλας|Θάσ|Θασ", re.I)
BAN = re.compile(r"απαγορευτικ|απαγόρευση απόπλου|δεμένα|κλειστ|ακυρ|δεν (θα )?(εκτελ|πραγματοπ)|ακινητοποι|κρίση του πλοιάρχου", re.I)
NORMAL = re.compile(r"κανονικά (γίνονται|εκτελούνται|πραγματοποιούνται)|άρση", re.I)
FERRY = re.compile(r"πλοί|γραμμ|δρομολόγ|ακτοπλο|φέρι|απόπλου|λιμάν|πορθμ", re.I)
AEGEAN = re.compile(r"Βόρει(ο|ου) Αιγαίο|Θρακικ|Β\. ?Αιγαίο|όλα τα λιμάνια|Βορειοανατολικ", re.I)

items, seen = [], set()
for q in QUERIES:
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": q, "hl": "el", "gl": "GR", "ceid": "GR:el"})
    try:
        root = ET.fromstring(get(url))
    except Exception as e:
        print("news fail", q, e, file=sys.stderr); continue
    for it in root.iter("item"):
        title = unescape(it.findtext("title") or "").strip()
        src = it.find("source")
        source = (src.text or "").strip() if src is not None else ""
        if source and title.endswith(" - " + source):
            title = title[: -len(" - " + source)]
        key = re.sub(r"\W+", "", title.lower())[:80]
        if not title or key in seen:
            continue
        try:
            dt = parsedate_to_datetime(it.findtext("pubDate"))
        except Exception:
            continue
        seen.add(key)
        items.append({"title": title, "source": source, "link": it.findtext("link") or "", "dt": dt})

def age_h(x): return (NOW - x["dt"]).total_seconds() / 3600

ban_k = ban_p = general = False
evidence, news = [], []
for x in sorted(items, key=lambda x: x["dt"], reverse=True):
    t = x["title"]
    local = bool(PORTS.search(t))
    if local and FERRY.search(t) and age_h(x) <= 72:
        news.append(x)
    if age_h(x) > 18 or not BAN.search(t) or NORMAL.search(t):
        continue
    if local and FERRY.search(t) or (local and re.search(r"απαγορευτικ|απόπλου", t, re.I)):
        if LINE_K.search(t): ban_k = True
        if LINE_P.search(t): ban_p = True
        evidence.append(x)
    elif re.search(r"απαγορευτικ|απαγόρευση απόπλου", t, re.I) and AEGEAN.search(t):
        general = True
        evidence.append(x)

def pub(x):
    return {"title": x["title"], "source": x["source"], "link": x["link"],
            "date": x["dt"].astimezone(timezone(timedelta(hours=2))).strftime("%d.%m.%Y %H:%M")}

# ---------- 2. Meteoalarm warnings for East Makedonia ----------
warnings = []
try:
    root = ET.fromstring(get("https://feeds.meteoalarm.org/feeds/meteoalarm-legacy-atom-greece"))
    A = "{http://www.w3.org/2005/Atom}"; C = "{urn:oasis:names:tc:emergency:cap:1.2}"
    for e in root.findall(A + "entry"):
        area = (e.findtext(C + "areaDesc") or "").strip()
        if area not in ("East Makedonia",):
            continue
        exp = e.findtext(C + "expires") or ""
        try:
            if datetime.fromisoformat(exp) < NOW: continue
        except Exception:
            pass
        ev = (e.findtext(C + "event") or "").strip()
        if re.fullmatch(r"(Yellow|Orange|Red) Warning", ev):
            continue
        w = {"event": ev, "severity": e.findtext(C + "severity") or "", "onset": e.findtext(C + "onset") or "", "expires": exp, "area": area}
        same = next((x for x in warnings if x["event"] == w["event"]), None)
        if same:
            same["onset"] = min(same["onset"], w["onset"]); same["expires"] = max(same["expires"], w["expires"])
        else:
            warnings.append(w)
except Exception as ex:
    print("meteoalarm fail", ex, file=sys.stderr)

# ---------- 3. go-thassos.gr departure times ----------
times = None
try:
    h = get("https://www.go-thassos.gr/gr/thassos-ferry-schedules-prices")
    txt = re.sub(r"<script.*?</script>|<style.*?</style>", "", h, flags=re.S)
    txt = re.sub(r"<[^>]+>", "\n", txt)
    def block(start, stop):
        i = txt.find(start); j = txt.find(stop, i + 1) if i >= 0 else -1
        seg = txt[i:j] if i >= 0 and j > i else ""
        ts = re.findall(r"\b([0-2]\d:[0-5]\d)\b", seg)
        # two lists back to back: split where time goes backwards
        for k in range(1, len(ts)):
            if ts[k] < ts[k - 1]:
                return ts[:k], ts[k:]
        return ts, []
    k_isl, k_main = block("Από Λιμένα", "Σκάλα Πρίνου - Καβάλα")
    p_isl, p_main = block("Από Σκάλα Πρίν", "Τιμές Εισιτηρίων")
    if len(k_isl) >= 5 and len(k_main) >= 5:
        times = {"k": {"isl": k_isl, "main": k_main}, "p": {"isl": p_isl, "main": p_main}}
except Exception as ex:
    print("go-thassos fail", ex, file=sys.stderr)

old = {}
try:
    old = json.load(open("data.json", encoding="utf-8"))
except Exception:
    pass
if times is None:
    times = old.get("times")

out = {
    "updated": NOW.isoformat(timespec="minutes"),
    "ban": {"keramoti": ban_k, "prinos": ban_p, "general": general, "evidence": [pub(x) for x in evidence[:5]]},
    "warnings": warnings,
    "news": [pub(x) for x in news[:8]],
    "times": times,
}
json.dump(out, open("data.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(json.dumps({k: out[k] for k in ("updated", "ban")}, ensure_ascii=False)[:600])
print("warnings", len(warnings), "news", len(news), "times", bool(times))
