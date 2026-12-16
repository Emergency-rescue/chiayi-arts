#!/usr/bin/env python3
"""嘉義藝文活動蒐集程式
抓取四個場館，以及嘉義縣市其他地點的演出／展覽／活動，輸出 events.json。

資料來源：
  - 嘉義縣表演藝術中心、嘉義市文化中心音樂廳：OPENTIX 售票系統（依場館名稱查詢）、
    文化部「文化活動」開放資料、ACCUPASS 活動通、神韻官網
  - 嘉義市立美術館：官網「當期展覽」「新展預告」「活動及推廣」
  - 嘉義市立博物館：官網「當期特展」「特展預告」「活動報名」「常設展」
  - 嘉義縣市其他地點：嘉義市政府「活動總覽」、嘉義市文化局「藝文活動」、
    嘉義市觀光旅遊網「活動消息」、KKTIX 與 ACCUPASS（搜尋「嘉義」）、
    集時通（市集）、HappenHere 好事有約（嘉義活動整理）
只用 Python 標準函式庫，可直接放到 GitHub Actions 排程執行。
"""
import difflib
import hashlib
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))
TODAY = datetime.now(TZ).date()
UA = {"User-Agent": "Mozilla/5.0 (ChiayiArtsCollector)"}
OUT = Path(__file__).with_name("events.json")
ALERT = Path(__file__).with_name("alert.txt")

OPENDATA = "https://cloud.culture.tw/frontsite/trans/SearchShowAction.do?method=doFindTypeJ&category=all"
ART = "https://chiayiartmuseum.chiayi.gov.tw"
MUS = "https://museum.chiayi.gov.tw"

CATEGORY = {"1": "音樂", "2": "戲劇", "3": "舞蹈", "4": "親子", "5": "獨立音樂", "6": "展覽",
            "7": "講座", "8": "電影", "11": "綜藝", "13": "競賽", "14": "徵選", "15": "其他",
            "17": "演唱會", "19": "研習課程", "200": "閱讀"}

V_PAC = "嘉義縣表演藝術中心"
V_CITY = "嘉義市文化中心音樂廳"
V_ART = "嘉義市立美術館"
V_MUS = "嘉義市立博物館"
V_CITY_OTHER = "嘉義市・其他地點"
V_CNTY_OTHER = "嘉義縣・其他地點"
MAIN_VENUES = (V_PAC, V_CITY, V_ART, V_MUS)

COUNTY_TOWNS = ("嘉義縣", "民雄", "太保", "朴子", "水上", "中埔", "竹崎", "梅山", "番路", "阿里山",
                "大林", "溪口", "新港", "六腳", "東石", "義竹", "鹿草", "布袋", "大埔", "故宮南院")
# 行政公告、徵件之類不是活動；但標題同時有「節、祭、市集…」的仍保留（例如管樂節的入選公告）
NOTICE = re.compile(r"公告|徵件|徵選|遴選|甄選|招募|補助|結果|名單|簡章|須知|志工|招標|報名表")
FEST = re.compile(r"節|祭|嘉年華|市集|音樂會|演唱|展覽|特展|踩街|晚會|跨年")


def not_event(title):
    return bool(NOTICE.search(title)) and not FEST.search(title)


def place_venue(text):
    """依地點文字判斷場館；不在嘉義就回傳 None。"""
    t = text or ""
    if "嘉義縣表演藝術中心" in t or "建國路二段265號" in t:
        return V_PAC
    if re.search(r"嘉義市.*文化(局|中心)", t) and "音樂廳" in t:
        return V_CITY
    if "嘉義市立美術館" in t:
        return V_ART
    if "嘉義市立博物館" in t:
        return V_MUS
    if any(x in t for x in COUNTY_TOWNS):
        return V_CNTY_OTHER
    if "嘉義" in t:
        return V_CITY_OTHER
    return None

WARN = []  # 抓取過程中發現的異常，最後寫進 events.json 與 alert.txt


def get(url, timeout=40, data=None, headers=None):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})}, data=data)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="ignore")


def clean(s):
    s = re.sub(r"<br\s*/?>", "\n", s or "", flags=re.I)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s)).replace("\xa0", " ")
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n\s*\n+", "\n", s)).strip()


def short(s, n=220):
    s = " ".join(clean(s).split())
    return s if len(s) <= n else s[:n].rstrip("，、。 ") + "…"


def roc(s):
    """115/10/24 -> 2026-10-24"""
    y, m, d = (int(x) for x in re.findall(r"\d+", s)[:3])
    return date(y + 1911, m, d).isoformat()


def ymd(s):
    y, m, d = (int(x) for x in re.findall(r"\d+", s)[:3])
    return date(y, m, d).isoformat()


def ev(**kw):
    base = dict(venue="", hall="", category="", title="", start="", end="", allDay=True,
                intro="", price="", organizer="", url="", ticket="", image="", source="")
    base.update(kw)
    return base


# ---------- 文化部開放資料：兩個演出場館 ----------
def venue_of(name):
    if "嘉義縣表演藝術中心" in name:
        return V_PAC, name.replace("嘉義縣表演藝術中心", "").strip() or ""
    if re.search(r"嘉義市(政府)?文化(局|中心).*(音樂廳|演藝廳)", name):
        return V_CITY, "音樂廳"
    return None, None


def from_opendata():
    data = json.loads(get(OPENDATA, timeout=90))
    rows = []
    for e in data:
        cat = CATEGORY.get(str(e.get("category")), "其他")
        org = "、".join(e.get("masterUnit") or []) or e.get("showUnit") or ""
        intro = short(e.get("descriptionFilterHtml") or "")
        link = e.get("sourceWebPromote") or e.get("webSales") or ""
        for s in e.get("showInfo") or []:
            v, hall = venue_of(s.get("locationName") or "")
            if not v:
                continue
            t0 = (s.get("time") or "").replace("/", "-")
            t1 = (s.get("endTime") or "").replace("/", "-")
            exhibit = cat == "展覽" or (t0[:10] != t1[:10] and t1)
            row = ev(venue=v, hall=hall, category=cat, title=e["title"].strip(),
                     intro=intro, price=("免費" if s.get("price") in ("0", "免費") else s.get("price") or ""),
                     organizer=org, url=link, ticket=e.get("webSales") or "",
                     image=e.get("imageUrl") or "", source="文化部文化活動開放資料")
            if exhibit:
                row.update(start=t0[:10], end=(t1 or t0)[:10], allDay=True)
            else:
                row.update(start=t0[:16], end=t1[:16] if t1 else "", allDay=False)
            rows.append(row)
    return rows


# ---------- OPENTIX：依場館名稱查詢 ----------
def fmt_price(lo, hi):
    if lo is None and hi is None:
        return ""
    lo, hi = lo or 0, hi or lo or 0
    if hi == 0:
        return "免費"
    return f"{lo:,}" if lo == hi else f"{lo:,}–{hi:,}"


def from_opentix():
    rows = []
    for q in ("嘉義縣表演藝術中心", "嘉義市政府文化局音樂廳"):
        body = json.dumps({"queryString": q, "language": "zh-CHT", "pageSize": 100}).encode()
        res = json.loads(get("https://search.opentix.life/search", data=body, headers={
            "Content-Type": "application/json;charset=UTF-8", "Accept": "application/json",
            "Referer": "https://www.opentix.life/", "x-ntch-d": "web"}))["result"]
        if res["hitsCount"] > len(res["found"]):
            WARN.append(f"OPENTIX「{q}」查到 {res['hitsCount']} 個節目，只讀到 {len(res['found'])} 個")
        for f in res["found"]:
            p = f["source"]
            for v in p.get("eventVenues") or []:
                venue, hall = venue_of(v.get("name") or "")
                if not venue:
                    continue
                for t in v.get("times") or []:
                    t0 = datetime.fromtimestamp(t["start"] / 1000, TZ)
                    t1 = datetime.fromtimestamp(t["end"] / 1000, TZ) if t.get("end") else None
                    rows.append(ev(venue=venue, hall=hall, category=p.get("displayCategory") or "其他",
                                   title=p["title"].strip(), start=t0.strftime("%Y-%m-%d %H:%M"),
                                   end=t1.strftime("%Y-%m-%d %H:%M") if t1 else "", allDay=False,
                                   intro=short(p.get("description") or ""),
                                   price=fmt_price(t.get("minPrice"), t.get("maxPrice")),
                                   organizer=p.get("organizers") or "",
                                   url=f"https://www.opentix.life/event/{p['id']}",
                                   ticket=f"https://www.opentix.life/event/{p['id']}",
                                   image=p.get("imageUrl") or "", source="OPENTIX 兩廳院售票"))
    return rows


# ---------- 神韻：官網巡演城市 ----------
def from_shenyun():
    base = "https://zh-tw.shenyun.com"
    page = get(f"{base}/tickets?from=org")
    cities = set(re.findall(r'href="(?:https://zh-tw\.shenyun\.com)?/([a-z0-9-]+)/[a-z0-9%-]+"', page))
    if len(cities) < 20:
        raise RuntimeError(f"神韻售票頁只找到 {len(cities)} 個城市連結，網站格式可能改了")
    rows = []
    for alias in sorted(c for c in cities if c.startswith("chiayi")):
        d = json.loads(get(f"{base}/{alias}/get-city-api?", headers={"X-Requested-With": "XMLHttpRequest"}))
        c = d["cityData"]
        venue, hall = venue_of(c.get("theaterName") or "")
        if not venue:
            continue
        prices = sorted(int(x) for x in re.findall(r"\d+", c.get("ticketPrice") or ""))
        for it in c.get("eventItems") or []:
            rows.append(ev(venue=venue, hall=hall, category="舞蹈", title="神韻藝術團",
                           start=it["timeStart"][:16], end=(it.get("timeEnd") or "")[:16], allDay=False,
                           intro="神韻藝術團巡迴演出，以中國古典舞、民族民間舞與東西方樂器合奏的樂團呈現約 20 個節目。"
                                 "門票僅在神韻官網販售。",
                           price=fmt_price(prices[0], prices[-1]) if prices else "",
                           organizer="、".join(json.loads(c.get("presenter") or "[]")).strip(),
                           url=f"{base}/{alias}", ticket=it.get("buyticketUrlDefault") or it.get("buyticketUrl") or "",
                           source="神韻官網"))
    return rows


# ---------- ACCUPASS 活動通：搜尋場館名稱，逐一確認地點 ----------
def from_accupass():
    ids = []
    for q in ("嘉義縣表演藝術中心", "嘉義市文化局音樂廳", "嘉義"):
        page = get("https://www.accupass.com/search?q=" + urllib.parse.quote(q))
        found = re.findall(r"/event/(\d{12,})", page)
        if not found:
            raise RuntimeError(f"ACCUPASS 搜尋「{q}」沒有任何結果，網站格式可能改了")
        ids += [i for i in found if i not in ids]
    rows, ld_missing = [], 0
    for i in ids:
        try:
            s = get(f"https://www.accupass.com/event/{i}", timeout=30)
        except Exception:
            continue
        lds = [json.loads(m) for m in re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', s, re.S)]
        e = next((x for x in lds if isinstance(x, dict) and x.get("@type") == "Event"), None)
        if not e:
            ld_missing += 1
            continue
        loc = e.get("location") or {}
        where = f"{loc.get('name', '')} {loc.get('address', '')}"
        desc = e.get("description") or ""
        if "建國路二段265號" in where or "嘉義縣表演藝術中心" in loc.get("name", ""):
            venue = V_PAC
            hall = next((h for h in ("演藝廳", "實驗劇場", "展覽室", "戶外廣場") if h in desc), "")
        elif re.search(r"嘉義市.*文化(局|中心)", where) and "音樂廳" in where + desc:
            venue, hall = V_CITY, "音樂廳"
        else:
            venue = place_venue(where)
            if not venue or venue in (V_PAC, V_CITY):
                continue  # 不在嘉義（線上活動、外縣市）
            hall = (loc.get("name") or loc.get("address") or "").strip()
        t0, t1 = e.get("startDate", ""), e.get("endDate", "")
        multi = t0[:10] != t1[:10] and t1
        org = (e.get("organizer") or {}).get("name", "") if isinstance(e.get("organizer"), dict) else ""
        rows.append(ev(venue=venue, hall=hall, category="展覽" if multi else "活動",
                       title=html.unescape(e.get("name", "")).strip(),
                       start=t0[:10] if multi else t0[:16].replace("T", " "),
                       end=(t1[:10] if multi else t1[:16].replace("T", " ")), allDay=bool(multi),
                       intro=short(desc), organizer=org, url=f"https://www.accupass.com/event/{i}",
                       ticket=f"https://www.accupass.com/event/{i}", image=e.get("image") or "",
                       source="ACCUPASS 活動通"))
    if ids and ld_missing == len(ids):
        raise RuntimeError("ACCUPASS 活動頁都讀不到活動資料，網站格式可能改了")
    return rows


# ---------- KKTIX：搜尋「嘉義」，同一齣戲的多個場次合併成一筆 ----------
def from_kktix():
    s = get("https://kktix.com/events.atom?search=" + urllib.parse.quote("嘉義"))
    entries = re.findall(r"<entry>(.*?)</entry>", s, re.S)
    if "<feed" not in s:
        raise RuntimeError("KKTIX 搜尋結果不是預期的格式，網站可能改了")
    groups = {}
    for en in entries:
        def tag(name):
            m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", en, re.S)
            return html.unescape(m.group(1)).strip() if m else ""
        content = clean(tag("content"))
        where = (re.search(r"地點：(.*)", content) or [None, ""])[1].strip()
        venue = place_venue(where)
        if not venue:
            continue
        times = re.findall(r"(\d{4})/(\d{2})/(\d{2}) (\d{2}:\d{2})", content)
        if not times:
            continue
        title = re.sub(r"^【[^】]*】\s*", "", tag("title")).strip()
        link = re.search(r'<link rel="alternate" type="text/html" href="([^"]+)"', en)
        t0 = "%s-%s-%s %s" % times[0]
        t1 = "%s-%s-%s %s" % times[-1] if len(times) > 1 else ""
        g = groups.setdefault((norm(title), venue), dict(
            title=title, venue=venue, hall=where.split("/")[0].strip(), intro=short(tag("summary")),
            organizer=clean(tag("name")), url=link.group(1) if link else "", sessions=[]))
        g["sessions"].append((t0, t1))
    rows = []
    for g in groups.values():
        ss = sorted(set(g.pop("sessions")))
        if len(ss) == 1 and (not ss[0][1] or ss[0][1][:10] == ss[0][0][:10]):
            t0, t1 = ss[0]
            rows.append(ev(**g, category="活動", start=t0, end=t1, allDay=False, ticket=g["url"],
                           source="KKTIX"))
        else:
            first, last = ss[0][0][:10], max((b or a) for a, b in ss)[:10]
            extra = f"共 {len(ss)} 場：" + "、".join(a[5:].replace("-", "/") for a, _ in ss[:12]) + \
                    ("…" if len(ss) > 12 else "") if len(ss) > 1 else ""
            g["intro"] = (extra + "。" if extra else "") + g["intro"]
            rows.append(ev(**g, category="活動", start=first, end=last, allDay=True, ticket=g["url"],
                           source="KKTIX"))
    return rows


# ---------- 嘉義市政府「活動總覽」 ----------
def from_city_calendar():
    base = "https://www.chiayi.gov.tw"
    s = get(f"{base}/News_Tourism_Calendar.aspx?n=1165&sms=9152")
    items = re.findall(r'<li class="list_activity">\s*<a href="([^"]+)" title="([^"]*)".*?'
                       r'(?:<img src="([^"]*)")?.*?活動時間：</span>(.*?)</li>', s, re.S)
    if not items:
        raise RuntimeError("嘉義市政府活動總覽讀不到任何活動，網站格式可能改了")
    rows = []
    for href, title, img, when in items:
        title = clean(title)
        d = re.findall(r"\d{4}-\d{2}-\d{2}", when)
        if not d or not_event(title):
            continue
        start, end = d[0], d[-1]
        if end < TODAY.isoformat():
            continue
        if (date.fromisoformat(end) - date.fromisoformat(start)).days > 120:
            continue  # 長期公告、常態服務，不是單一活動
        url = f"{base}{href}" if href.startswith("/") else f"{base}/{href}"
        org, intro = "", ""
        try:
            page = get(url, timeout=30)
            page = re.sub(r"<script.*?</script>", "", page, flags=re.S)
            m = re.search(r"發布單位：\s*(.+?)\s*(?:活動開始日期|\n|$)", clean(page))
            org = m.group(1).strip() if m else ""
            body = re.search(r"活動結束日期：[0-9-]+(.*?)(相關圖片|附件下載|:::)", clean(page), re.S)
            intro = short(body.group(1)) if body else ""
        except Exception:
            pass
        if "美術館" in org or "博物館" in org:
            continue  # 這兩館已經直接從官網抓
        rows.append(ev(venue=place_venue(title + " " + org) or V_CITY_OTHER, hall="",
                       category="活動", title=title, start=start, end=end, intro=intro,
                       organizer=org, url=url, image=img or "", source="嘉義市政府・活動總覽"))
    return rows


# ---------- 嘉義市文化局「藝文活動」 ----------
def from_cabcy():
    base = "https://cabcy.chiayi.gov.tw"
    s = get(f"{base}/web/cabcych/HotActivitiesList")
    cards = re.findall(r'<li class="item-static.*?</li>\s*(?=<li class="item-static|</ul>)', s, re.S)
    if not cards:
        raise RuntimeError("嘉義市文化局藝文活動讀不到任何活動，網站格式可能改了")
    rows = []
    for c in cards:
        title = clean((re.search(r'card-text-name">(.*?)</div>', c, re.S) or [None, ""])[1])
        if not title or not_event(title):
            continue
        cat = clean((re.search(r'event-list-type">\s*<span[^>]*>(.*?)</span>', c, re.S) or [None, ""])[1])
        d = [ymd(x) for x in re.findall(r"\d{4}\.\d{2}\.\d{2}", c)]
        if not d or d[-1] < TODAY.isoformat():
            continue
        href = re.search(r'class="btn-grey[^"]*" href="([^"]+)"', c)
        img = re.search(r'<img[^>]+src="([^"]+)"', c)
        url = (base + href.group(1)) if href and href.group(1).startswith("/") else (href.group(1) if href else "")
        rows.append(ev(venue=place_venue(title) or V_CITY_OTHER, category=(cat.replace("活動", "") or "活動"),
                       title=title, start=d[0], end=d[-1], organizer="嘉義市政府文化局", url=url,
                       image=(base + img.group(1)) if img and img.group(1).startswith("/") else (img.group(1) if img else ""),
                       source="嘉義市文化局・藝文活動"))
    return rows


# ---------- 嘉義市觀光旅遊網「活動消息」（只收有起訖日期的活動） ----------
def from_travel():
    base = "https://travel.chiayi.gov.tw"
    rows = []
    for p in (1, 2):
        s = get(f"{base}/ActivityInfo/C000001?&PageIndex={p}")
        blocks = re.findall(r'<a href="(/ActivityInfo/C000001\?ID=[^"]+)" class="kf-item[^"]*">(.*?)</a>', s, re.S)
        if p == 1 and not blocks:
            raise RuntimeError("嘉義市觀光旅遊網讀不到任何活動，網站格式可能改了")
        for href, b in blocks:
            d = [roc(x) for x in re.findall(r"<span>(\d{3}/\d{2}/\d{2})\s*</span>", b)]
            if len(d) < 2 or d[-1] < TODAY.isoformat():
                continue  # 只有一個日期的多半是旅遊文章，不是活動
            title = clean(re.search(r'kf-title[^>]*>(.*?)</div>', b, re.S).group(1))
            if not_event(title):
                continue
            badge = clean((re.search(r'badge[^>]*>(.*?)</span>', b, re.S) or [None, ""])[1])
            txt = clean((re.search(r'kf-txt[^>]*>(.*?)</div>', b, re.S) or [None, ""])[1])
            img = re.search(r'<img src="([^"]+)"', b)
            rows.append(ev(venue=place_venue(title) or V_CITY_OTHER, category=badge.replace("活動", "") or "活動",
                           title=title, start=d[0], end=d[-1], intro=short(txt), organizer="嘉義市政府",
                           url=base + html.unescape(href),
                           image=(base + html.unescape(img.group(1))) if img else "",
                           source="嘉義市觀光旅遊網"))
    return rows


# ---------- HappenHere 好事有約：嘉義各分類頁，逐一讀活動頁的結構化資料 ----------
HH_PAGES = ("events", "events/this-week", "events/this-month", "events/next-month",
            "markets", "exhibitions", "family", "christmas", "countdown")


def guess_cat(title, label=""):
    t = f"{label} {title}"
    for k, c in (("市集", "市集"), ("展", "展覽"), ("講座", "講座"), ("課", "課程"),
                 (r"音樂|演唱|樂團|爵士", "音樂"), (r"劇|戲|舞", "戲劇舞蹈"), (r"節|祭|嘉年華|跨年|晚會|踩街", "節慶")):
        if re.search(k, t):
            return c
    return label or "活動"


def ld_event(page):
    for m in re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', page, re.S):
        try:
            d = json.loads(m)
        except ValueError:
            continue
        for x in (d.get("@graph") or [d]) if isinstance(d, dict) else []:
            if isinstance(x, dict) and x.get("@type") == "Event":
                return x
    return None


def ld_row(e, **kw):
    """把網頁裡 schema.org 的 Event 轉成一筆活動；不在嘉義就回傳 None。"""
    loc = e.get("location") or {}
    addr = loc.get("address") or {}
    if isinstance(addr, dict):
        addr = "".join(str(addr.get(k) or "") for k in ("addressRegion", "addressLocality", "streetAddress"))
    place = (loc.get("name") or "").strip()
    venue = place_venue(f"{place} {addr}")
    if not venue:
        return None
    t0, t1 = e.get("startDate") or "", e.get("endDate") or ""
    multi = bool(t1) and t0[:10] != t1[:10]
    tm = ""
    if multi and len(t0) > 10 and len(t1) > 10 and t0[11:16] != "00:00":
        tm = f"每天 {t0[11:16]}–{t1[11:16]}"
    org = e.get("organizer") or {}
    row = ev(venue=venue, hall=place if venue in (V_CITY_OTHER, V_CNTY_OTHER) else "",
             title=html.unescape(e.get("name") or "").strip(), intro=short(e.get("description") or ""),
             organizer=(org.get("name") or "") if isinstance(org, dict) else "",
             price="免費" if e.get("isAccessibleForFree") else "",
             start=t0[:10] if multi else t0[:16].replace("T", " "),
             end=(t1[:10] if multi else t1[:16].replace("T", " ")), allDay=multi, **kw)
    if tm:
        row["timeText"] = tm
    if venue == V_PAC:
        row["hall"] = next((h for h in ("演藝廳", "實驗劇場", "展覽室", "戶外廣場") if h in place), "")
    return row


def md_date(m, d):
    """「12/17」這種沒有年份的日期：取離今天最近的那一年。"""
    best = None
    for y in (TODAY.year - 1, TODAY.year, TODAY.year + 1):
        try:
            x = date(y, m, d)
        except ValueError:
            continue
        if best is None or abs((x - TODAY).days) < abs((best - TODAY).days):
            best = x
    return best


def hh_page(s, u):
    """讀 HappenHere 活動頁。有結構化資料就用；沒有（不少活動頁是空的）就讀畫面上的日期、時間、地點欄位。"""
    e = ld_event(s)
    title = clean((re.search(r"<h1[^>]*>(.*?)</h1>", s, re.S) or [None, ""])[1])
    label = clean((re.search(r'class="category-badge[^"]*">(.*?)</span>', s, re.S) or [None, ""])[1])
    link = re.search(r'class="official-action[^"]*" href="([^"]+)"', s) or \
        re.search(r'href="([^"]+)" class="official-action', s)
    kw = dict(category=guess_cat(title or (e or {}).get("name", ""), "" if label == "其他" else label),
              url=u, ticket=html.unescape(link.group(1)) if link else "", source="HappenHere 好事有約")
    row = ld_row(e, **kw) if e else hh_fields(s, title, kw) if title else None
    if not row or not_event(row["title"]):
        return None
    a, b = day_range(row)
    if a and b and (date.fromisoformat(b) - date.fromisoformat(a)).days > 120:
        return None  # 長期公告、常態服務，不是單一活動
    if row["end"].endswith("23:59"):
        row["end"] = ""
    if row["hall"] in ("線上活動", "嘉義市", "嘉義縣"):
        row["hall"] = ""
    return row


def hh_fields(s, title, kw):
    # 只讀主要活動區塊；頁面下方「相關活動」也有同樣的日期、地點欄位，不能混進來
    main = s[s.find("<h1"):]
    cut = [x for x in (main.find("action-dock"), main.find("相關活動")) if x > 0]
    main = main[:min(cut)] if cut else main
    fields = {}
    for k, v in re.findall(r"<dt>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>", main, re.S):
        fields.setdefault(clean(k), clean(v))
    txt = fields.get("日期", "")
    full = re.findall(r"(\d{4})[/.-](\d{1,2})[/.-](\d{1,2})", txt)
    if full:
        d0, d1 = (date(int(a), int(b), int(c)) for a, b, c in (full[0], full[-1]))
    else:
        md = re.findall(r"(?<!\d)(\d{1,2})/(\d{1,2})(?!\d)", txt)
        if not md:
            return None
        d0 = md_date(int(md[0][0]), int(md[0][1]))
        d1 = md_date(int(md[-1][0]), int(md[-1][1]))
    if not d0 or not d1:
        return None
    if d1 < d0:
        d1 = date(d0.year + (1 if d1.month < d0.month else 0), d1.month, d1.day)
    where = fields.get("地點", "")
    venue = place_venue(where) or V_CITY_OTHER  # 這些頁面都來自 HappenHere 的嘉義分類
    tm = re.findall(r"\d{1,2}:\d{2}", fields.get("時間", ""))
    body = s[s.find("<h1"):]
    body = body[:body.find("相關活動")] if "相關活動" in body else body
    intro = re.search(r"活動介紹\s*</[^>]+>(.*?)(?:主辦單位|<div class=\"action-dock)", body, re.S)
    org = re.search(r"主辦單位\s*</[^>]+>\s*(.*?)(?:資料來源|</div>)", body, re.S)
    row = ev(venue=venue, title=title, intro=short(intro.group(1)) if intro else "",
             organizer=clean(org.group(1)) if org else "", **kw)
    row["hall"] = where.split(" ")[0] if venue in (V_CITY_OTHER, V_CNTY_OTHER) else ""
    if venue == V_PAC:
        row["hall"] = next((h for h in ("演藝廳", "實驗劇場", "展覽室", "戶外廣場") if h in where), "")
    if d0 == d1 and tm:
        row.update(start=f"{d0} {tm[0]:0>5}", end=f"{d0} {tm[1]:0>5}" if len(tm) > 1 else "", allDay=False)
    else:
        row.update(start=d0.isoformat(), end=d1.isoformat(), allDay=True)
        if tm:
            row["timeText"] = f"每天 {tm[0]}–{tm[1]}" if len(tm) > 1 else f"每天 {tm[0]} 起"
    return row


def from_happenhere():
    base = "https://happenhere.tw"
    urls = []
    for p in HH_PAGES:
        try:
            s = get(f"{base}/chiayi/{p}/", timeout=30)
        except Exception:
            if p == "events":
                raise
            continue
        urls += [u for u in re.findall(r'https://happenhere\.tw/events/evt_[0-9a-f]+/', s) +
                 [base + x for x in re.findall(r'href="(/events/evt_[0-9a-f]+/)"', s)] if u not in urls]
    if not urls:
        raise RuntimeError("HappenHere 嘉義頁面讀不到任何活動連結，網站格式可能改了")
    rows, missing = [], 0
    for u in urls:
        try:
            s = get(u, timeout=30)
        except Exception:
            continue
        r = hh_page(s, u)
        if r:
            rows.append(r)
        else:
            missing += 1
    if missing == len(urls):
        raise RuntimeError("HappenHere 活動頁都讀不到日期和名稱，網站格式可能改了")
    return rows


# ---------- 集時通：嘉義縣、嘉義市的市集 ----------
def from_jstmarket():
    base = "https://jstmarket.tw"
    slugs = []
    for city in ("chiayi-county", "chiayi-city"):
        s = get(f"{base}/markets?region=south&city={city}", timeout=40)
        if "場市集" not in s:
            raise RuntimeError("集時通市集列表不是預期的格式，網站可能改了")
        found = [x for x in re.findall(r'href="/markets/([a-z0-9-]+)"', s) if x != "past"]
        total = re.search(r"共\s*(?:<!--.*?-->\s*|<[^>]+>\s*)*(\d+)\s*(?:<!--.*?-->\s*|<[^>]+>\s*)*場市集", s, re.S)
        if total and int(total.group(1)) > len(set(found)):
            WARN.append(f"集時通 {city} 顯示 {total.group(1)} 場市集，只讀到 {len(set(found))} 場")
        slugs += [x for x in found if x not in slugs]
    groups = {}
    for slug in slugs:
        try:
            e = ld_event(get(f"{base}/markets/{slug}", timeout=30))
        except Exception:
            continue
        if not e:
            continue
        r = ld_row(e, category="市集", url=f"{base}/markets/{slug}", source="集時通")
        if r:
            groups.setdefault((norm(r["title"]), r["venue"], r["hall"]), []).append(r)
    if slugs and not groups:
        raise RuntimeError("集時通市集頁都讀不到活動資料，網站格式可能改了")
    rows = []
    for g in groups.values():
        # 同一個市集辦好幾天，集時通是一天一頁：合併成一筆，簡介寫出每一天
        g.sort(key=lambda r: r["start"])
        if len(g) == 1:
            rows.append(g[0])
            continue
        r = dict(g[0])
        days = sorted({x["start"][:10] for x in g})
        tm = {(x["start"][11:16], (x["end"] or "")[11:16]) for x in g if not x["allDay"]}
        r.update(start=days[0], end=max((x["end"] or x["start"])[:10] for x in g), allDay=True,
                 intro=f"共 {len(days)} 天：" + "、".join(d[5:].replace("-", "/") for d in days) + "。" + r["intro"])
        if len(tm) == 1:
            a, b = tm.pop()
            r["timeText"] = f"每天 {a}–{b}" if b else f"每天 {a} 起"
        rows.append(r)
    return rows


# ---------- 嘉義市立美術館 ----------
def art_exhibitions(n, label):
    s = get(f"{ART}/News_Photo.aspx?n={n}&sms=14831")
    rows = []
    for block in re.findall(r'<div class="area-essay message".*?</a>', s, re.S):
        href = re.search(r'href="([^"]+)"', block).group(1)
        title = clean(re.search(r'class="caption">\s*<span>(.*?)</span>', block, re.S).group(1))
        dates = re.findall(r"\d{4}/\d{2}/\d{2}", re.search(r'class="date">(.*?)</div>', block, re.S).group(1))
        intro = re.search(r'class="intro">\s*<span>(.*?)</span>', block, re.S)
        place = re.search(r'class="place">\s*<span>(.*?)</span>', block, re.S)
        img = re.search(r'<img src="([^"]+)"', block)
        rows.append(ev(venue=V_ART, hall=clean(place.group(1)) if place else "", category="展覽",
                       title=title, start=ymd(dates[0]) if dates else "",
                       end=ymd(dates[-1]) if dates else "", intro=short(intro.group(1)) if intro else "",
                       price="", organizer=V_ART, url=f"{ART}/{href}", image=img.group(1) if img else "",
                       source=f"嘉義市立美術館官網・{label}"))
    return rows


def art_activities():
    s = get(f"{ART}/News_Photo.aspx?n=13594&sms=14832")
    rows = []
    for block in re.findall(r'<div class="area-figure page-figure".*?</a>', s, re.S):
        href = re.search(r'href="([^"]+)"', block).group(1)
        title = clean(re.search(r'class="figcaption"><span>(.*?)</span>', block, re.S).group(1))
        if re.search(r"徵件|簡章|徵選|招募", title):
            continue
        d = re.findall(r"(\d{4})\s*/\s*(\d{2})\s*/\s*(\d{2})", re.search(r'class="label">(.*?)</div>', block, re.S).group(1))
        d = [date(int(a), int(b), int(c)).isoformat() for a, b, c in d]
        start = d[0] if d else ""
        end = d[-1] if d else start
        if end < start:  # 網站偶有結束日填錯
            end = start
        intro = re.search(r'class="p">\s*<p><span>(.*?)</span></p>', block, re.S)
        img = re.search(r'<img src="([^"]+)"', block)
        cat = ("講座" if "講座" in title else "廣播" if "廣波" in title
               else "展覽" if re.search(r"展|園區", title) else "活動")
        rows.append(ev(venue=V_ART, category=cat, title=title, start=start, end=end,
                       intro=short(intro.group(1)) if intro else "", organizer=V_ART,
                       url=f"{ART}/{href}", image=img.group(1) if img else "",
                       source="嘉義市立美術館官網・活動及推廣"))
    return rows


# ---------- 嘉義市立博物館 ----------
def mus_list(path, label, cat):
    s = get(f"{MUS}/{path}")
    rows = []
    pat = (r'<a href="((?:Exhibition|OnlineApply)Detail[^"]+)".*?<img src="([^"]*)".*?'
           r'kf-title[^>]*>(.*?)</div>.*?時間 :(.*?)</p>.*?地點 :(.*?)</p>.*?kf-txt[^>]*>(.*?)</div>')
    for href, img, title, when, where, txt in re.findall(pat, s, re.S):
        parts = [p.strip() for p in clean(when).split("~")]
        start = roc(parts[0])
        end = roc(parts[-1])
        badge = None
        rows.append(ev(venue=V_MUS, hall=clean(where).replace("嘉義市立博物館", "").strip(),
                       category=cat, title=clean(title), start=start, end=end, intro=short(txt),
                       organizer=V_MUS, url=f"{MUS}/{html.unescape(href)}",
                       image=(f"{MUS}/{img.lstrip('/')}" if img and not img.startswith("http") else img),
                       source=f"嘉義市立博物館官網・{label}"))
    return rows


def mus_permanent():
    items = [("ChildrenRoom", "1F 兒童廳", "兒童廳「探索嘉園」",
              "以遊戲、觀賞、空間展示的方式，讓孩子認識嘉義的城市與生活。"),
             ("Prospect", "2F 常設展", "常設展「展望諸羅」",
              "嘉義是石猴的故鄉，透過石猴雕刻與在地文物認識諸羅的歷史與地景。"),
             ("KojiCeramic", "3F 交趾陶館", "交趾陶館「建築上搬戲－來聽廟尪仔講古」",
              "以廟宇建築上的交趾陶作品，講述傳統戲曲與民間故事。")]
    return [ev(venue=V_MUS, hall=h, category="常設展", title=t, start="", end="", intro=i,
               price="免費", organizer=V_MUS,
               url=f"{MUS}/Exhibition/PermanentExhibition/{k}.htm", source="嘉義市立博物館官網・常設展")
            for k, h, t, i in items]


def merge_runs(rows):
    """同場館、同名、日期相連的展覽合併成一筆（開放資料常把長展期切成每月一筆）。"""
    rows.sort(key=lambda r: (r["venue"], r["title"], r["allDay"], r["start"]))
    out = []
    for r in rows:
        p = out[-1] if out else None
        if (p and r["allDay"] and p["allDay"] and p["venue"] == r["venue"] and p["title"] == r["title"]
                and r["start"] and p["end"]
                and date.fromisoformat(r["start"]) <= date.fromisoformat(p["end"]) + timedelta(days=1)):
            p["end"] = max(p["end"], r["end"])
            continue
        if p and all(p[k] == r[k] for k in ("venue", "title", "start", "end", "hall")):
            continue  # 完全重複
        out.append(r)
    return out


def enrich(rows):
    """開放資料常沒有簡介和圖片：到售票頁（OPENTIX 等）讀網頁的摘要與主視覺補上。"""
    cache = {}
    for r in rows:
        if (r["intro"] and r["image"]) or not r["url"].startswith("http"):
            continue
        if r["venue"] not in (V_PAC, V_CITY):
            continue
        u = r["url"]
        if u not in cache:
            try:
                s = get(u, timeout=30)
                d = re.search(r'property="og:description" content="([^"]*)"', s) or \
                    re.search(r'name="description" content="([^"]*)"', s)
                im = re.search(r'property="og:image" content="([^"]*)"', s)
                cache[u] = (html.unescape(d.group(1)) if d else "", im.group(1) if im else "")
            except Exception:
                cache[u] = ("", "")
        desc, img = cache[u]
        # 摘要開頭是「時間:…,地點:A,B,C,主辦單位:X,」，去掉這段只留節目介紹
        if desc.startswith("時間:"):
            m = re.search(r"主辦單位:([^,]*),", desc)
            if m:
                if not r["organizer"]:
                    r["organizer"] = m.group(1).strip()
                desc = desc[m.end():]
            else:
                parts = desc.split(",")
                while parts and len(parts[0]) < 40 and "。" not in parts[0]:
                    parts.pop(0)
                desc = ",".join(parts)
        if desc and not r["intro"]:
            r["intro"] = short(desc)
        if img and not r["image"]:
            r["image"] = img


# 同一場演出常同時出現在好幾個來源，依這個順序保留資料最完整的一筆
PRIORITY = {"OPENTIX": 0, "文化部開放資料": 1, "ACCUPASS": 2, "神韻官網": 3, "KKTIX": 4,
            "嘉義市文化局・藝文活動": 5, "嘉義市政府・活動總覽": 6, "嘉義市觀光旅遊網": 7,
            "集時通": 8, "HappenHere": 10}


def norm(t):
    return re.sub(r"[\W_]+", "", t).lower()


def same_show(a, b):
    x, y = norm(a["title"]), norm(b["title"])
    return bool(x and y) and (x in y or y in x or difflib.SequenceMatcher(None, x, y).ratio() >= 0.5)


def close_title(a, b):
    x, y = norm(a["title"]), norm(b["title"])
    if not x or not y:
        return False
    if min(len(x), len(y)) >= 6 and (x in y or y in x):
        return True
    return difflib.SequenceMatcher(None, x, y).ratio() >= 0.7


def event_id(r):
    """每筆活動固定的代號，試算表用它對應等級、認領和留言。
    多日活動不含日期（來源常調整起日）；單場演出含開演時間（同名不同場次要分開）。"""
    key = f"{norm(r['title'])}|{r['venue']}" + ("" if r["allDay"] else f"|{r['start'][:16]}")
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]


def day_range(r):
    a = (r["start"] or "")[:10]
    return a, ((r["end"] or r["start"]) or "")[:10]


def near_venue(a, b):
    return a["venue"] == b["venue"] or bool({a["venue"], b["venue"]} & {V_CITY_OTHER, V_CNTY_OTHER})


def find_twin(out, r):
    """在已收錄的活動中，找出跟 r 是同一個活動的那一筆（確定是同一個才合併）。"""
    if not r["start"]:
        return None
    a, b = day_range(r)
    for o in out:
        if not o["start"]:
            continue
        oa, ob = day_range(o)
        if not (oa <= b and a <= ob):
            continue  # 日期沒有重疊
        if not r["allDay"] and not o["allDay"]:
            # 兩筆都是單場演出：同場館、同一開演時間、名稱相近
            if o["venue"] == r["venue"] and o["start"][:16] == r["start"][:16] and same_show(o, r):
                return o
        elif close_title(o, r) and near_venue(o, r):
            # 至少一筆是多日活動（或一個網站寫單場、另一個寫成期間）：名稱很接近、日期重疊
            return o
    return None


def dedupe(rows):
    rows.sort(key=lambda r: PRIORITY.get(r.get("job"), 9))
    out = []
    for r in rows:
        twin = find_twin(out, r)
        if twin:
            for k in ("hall", "intro", "price", "organizer", "image", "ticket", "end", "timeText"):
                if not twin.get(k) and r.get(k):
                    twin[k] = r[k]
            also = twin.setdefault("also", [])
            if r["source"] != twin["source"] and all(x["source"] != r["source"] for x in also):
                also.append({"source": r["source"], "url": r["url"]})
        else:
            out.append(r)
    return out


def flag_maybe_dups(rows):
    """不確定是不是同一個活動的，不合併，只在網頁上提醒「可能重複」，交給人判斷。
    條件：日期完全相同且地點相同、名稱卻不同；或名稱有幾分像、日期又重疊。"""
    for i, r in enumerate(rows):
        if not r["start"]:
            continue
        for o in rows[i + 1:]:
            if not o["start"] or not near_venue(o, r):
                continue
            ra, rb = day_range(r)
            oa, ob = day_range(o)
            if not (oa <= rb and ra <= ob):
                continue
            same_place = (r["hall"] and r["hall"] == o["hall"] and (ra, rb) == (oa, ob)
                          and (r["allDay"] or o["allDay"] or r["start"][:16] == o["start"][:16]))
            x, y = norm(r["title"]), norm(o["title"])
            m = difflib.SequenceMatcher(None, x, y).find_longest_match(0, len(x), 0, len(y))
            # 同一場館、同一天，名稱有一段相同（例如「神韻」）：一邊寫單場、一邊寫整天，常是同一個
            same_day = (r["venue"] == o["venue"] and r["venue"] in MAIN_VENUES and ra == rb == oa == ob
                        and (r["allDay"] or o["allDay"]) and m.size >= 2)
            if same_place or same_day or (same_show(o, r) and (r["allDay"] or o["allDay"] or r["start"][:16] == o["start"][:16])):
                if o["title"] not in r.setdefault("maybeDup", []):
                    r["maybeDup"].append(o["title"])
                if r["title"] not in o.setdefault("maybeDup", []):
                    o["maybeDup"].append(r["title"])


def alive(r):
    last = (r["end"] or r["start"])[:10]
    return not last or date.fromisoformat(last) >= TODAY


def main():
    # name, 抓取函式, 是否檢查筆數：上次還有未結束的活動、這次卻歸零或掉一半以上，就視為異常
    jobs = [
        ("OPENTIX", from_opentix, True),
        ("文化部開放資料", from_opendata, True),
        ("ACCUPASS", from_accupass, True),
        ("神韻官網", from_shenyun, True),
        ("美術館・當期展覽", lambda: art_exhibitions(13589, "當期展覽"), True),
        ("美術館・新展預告", lambda: art_exhibitions(13590, "新展預告"), False),
        ("美術館・活動", art_activities, True),
        ("博物館・當期特展", lambda: mus_list("ExhibitionListC003310.aspx?appname=ExhibitionListC003310", "當期特展", "特展"), True),
        ("博物館・特展預告", lambda: mus_list("ExhibitionListC003310.aspx?appname=ExhibitionListC003320&SearchAdvanced=true", "特展預告", "特展"), False),
        ("博物館・活動 p1", lambda: mus_list("OnlineApplyListC003110.aspx?appname=OnlineApplyListC003110&SearchAdvanced=true", "活動報名", "活動"), False),
        ("博物館・常設展", mus_permanent, True),
        ("KKTIX", from_kktix, False),
        ("嘉義市文化局・藝文活動", from_cabcy, False),
        ("嘉義市政府・活動總覽", from_city_calendar, True),
        ("嘉義市觀光旅遊網", from_travel, False),
        ("集時通", from_jstmarket, False),
        ("HappenHere", from_happenhere, True),
    ]
    # 上一次的結果：某個來源這次抓失敗或筆數異常時，沿用它上次的資料，避免網頁上整館消失
    previous = []
    if OUT.exists():
        try:
            previous = json.loads(OUT.read_text(encoding="utf-8")).get("events", [])
        except Exception:
            previous = []

    rows, report = [], []
    for name, fn, steady in jobs:
        old = [r for r in previous if r.get("job") == name and alive(r)]
        try:
            got = fn()
        except Exception as e:  # 單一來源失敗不影響其他來源
            rows += old
            report.append({"source": name, "ok": False, "error": str(e)[:200], "kept": len(old)})
            WARN.append(f"{name}：抓取失敗（{str(e)[:120]}），先沿用上次的 {len(old)} 筆")
            continue
        for r in got:
            r["job"] = name
        item = {"source": name, "ok": True, "count": len(got)}
        bad = [r for r in got if not r["title"] or (name != "博物館・常設展" and not r["start"])]
        if bad:
            WARN.append(f"{name}：有 {len(bad)} 筆缺少活動名稱或日期，網站格式可能改了")
        n_new = len([r for r in got if alive(r)])
        if steady and old and (n_new == 0 or (len(old) >= 4 and n_new < len(old) / 2)):
            # 筆數暴跌：多半是對方網站或資料暫時不完整。補回上次有、這次沒有的活動
            seen = {(norm(r["title"]), r["start"]) for r in got}
            back = [r for r in old if (norm(r["title"]), r["start"]) not in seen]
            got += back
            item.update(warn=True, kept=len(back))
            WARN.append(f"{name}：這次只抓到 {n_new} 筆尚未結束的活動，上次有 {len(old)} 筆，"
                        f"疑似對方資料不完整或網站改版，已先補回上次的 {len(back)} 筆")
        rows += got
        report.append(item)

    if not any(x["ok"] for x in report):
        ALERT.write_text("所有來源都抓取失敗，網頁維持前一次的資料。\n", encoding="utf-8")
        sys.exit("所有來源都抓取失敗，保留原本的 events.json 不覆寫")

    rows = dedupe(merge_runs(rows))
    keep = [r for r in rows if alive(r)]
    enrich(keep)
    flag_maybe_dups(keep)
    keep.sort(key=lambda r: (r["start"] or "0000", r["venue"], r["title"]))
    seen_ids = {}
    for r in keep:
        i = event_id(r)
        seen_ids[i] = seen_ids.get(i, 0) + 1
        r["id"] = i if seen_ids[i] == 1 else f"{i}-{seen_ids[i]}"
    for v in MAIN_VENUES:
        if not any(r["venue"] == v for r in keep):
            WARN.append(f"{v}：目前一筆活動都沒有，請到官網確認是否真的沒有活動，或是抓取程式需要修改")

    payload = {"updated": datetime.now(TZ).strftime("%Y-%m-%d %H:%M"), "sources": report,
               "warnings": WARN, "events": keep}
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    for x in report:
        print(x)
    print(f"共 {len(keep)} 筆 → {OUT}")

    # 給 GitHub 的執行摘要頁，以及「有異常就通知」用的 alert.txt
    lines = ["## 嘉義藝文活動 每日抓取結果", "", f"共 {len(keep)} 筆，更新時間 {payload['updated']}", "",
             "| 來源 | 狀態 | 筆數 |", "|---|---|---|"]
    for x in report:
        st = "❌ 失敗" if not x["ok"] else "⚠️ 筆數異常" if x.get("warn") else "✅"
        lines.append(f"| {x['source']} | {st} | {x.get('count', '—')} |")
    if WARN:
        lines += ["", "### 需要注意", ""] + [f"- {w}" for w in WARN]
        ALERT.write_text("\n".join(WARN) + "\n", encoding="utf-8")
        print("\n[需要注意]\n" + "\n".join(WARN), file=sys.stderr)
    elif ALERT.exists():
        ALERT.unlink()
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
