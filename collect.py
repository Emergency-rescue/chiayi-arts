#!/usr/bin/env python3
"""嘉義藝文活動蒐集程式
抓取四個場館的演出／展覽／活動，輸出 events.json。

資料來源：
  - 嘉義縣表演藝術中心、嘉義市文化中心音樂廳：文化部「文化活動」開放資料
  - 嘉義市立美術館：官網「當期展覽」「新展預告」「活動及推廣」
  - 嘉義市立博物館：官網「當期特展」「特展預告」「活動報名」「常設展」
只用 Python 標準函式庫，可直接放到 GitHub Actions 排程執行。
"""
import html
import json
import re
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))
TODAY = datetime.now(TZ).date()
UA = {"User-Agent": "Mozilla/5.0 (ChiayiArtsCollector)"}
OUT = Path(__file__).with_name("events.json")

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


def get(url, timeout=40):
    req = urllib.request.Request(url, headers=UA)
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


def main():
    jobs = [
        ("文化部開放資料", from_opendata),
        ("美術館・當期展覽", lambda: art_exhibitions(13589, "當期展覽")),
        ("美術館・新展預告", lambda: art_exhibitions(13590, "新展預告")),
        ("美術館・活動", art_activities),
        ("博物館・當期特展", lambda: mus_list("ExhibitionListC003310.aspx?appname=ExhibitionListC003310", "當期特展", "特展")),
        ("博物館・特展預告", lambda: mus_list("ExhibitionListC003310.aspx?appname=ExhibitionListC003320&SearchAdvanced=true", "特展預告", "特展")),
        ("博物館・活動 p1", lambda: mus_list("OnlineApplyListC003110.aspx?appname=OnlineApplyListC003110&SearchAdvanced=true", "活動報名", "活動")),
        ("博物館・常設展", mus_permanent),
    ]
    # 上一次的結果：某個來源這次抓失敗時，沿用它上次的資料，避免網頁上整館消失
    previous = []
    if OUT.exists():
        try:
            previous = json.loads(OUT.read_text(encoding="utf-8")).get("events", [])
        except Exception:
            previous = []

    rows, report = [], []
    for name, fn in jobs:
        try:
            got = fn()
            if name == "文化部開放資料" and not got:
                raise RuntimeError("開放資料回傳 0 筆嘉義場館活動，疑似格式改變")
            for r in got:
                r["job"] = name
            rows += got
            report.append({"source": name, "ok": True, "count": len(got)})
        except Exception as e:  # 單一來源失敗不影響其他來源
            old = [r for r in previous if r.get("job") == name]
            rows += old
            report.append({"source": name, "ok": False, "error": str(e)[:200], "kept": len(old)})
            print(f"[warn] {name}: {e}（沿用上次 {len(old)} 筆）", file=sys.stderr)

    if not any(x["ok"] for x in report):
        sys.exit("所有來源都抓取失敗，保留原本的 events.json 不覆寫")

    rows = merge_runs(rows)
    # 只保留尚未結束（或無日期的常設展）
    keep = []
    for r in rows:
        last = (r["end"] or r["start"])[:10]
        if not last or date.fromisoformat(last) >= TODAY:
            keep.append(r)
    enrich(keep)
    keep.sort(key=lambda r: (r["start"] or "0000", r["venue"]))
    payload = {"updated": datetime.now(TZ).strftime("%Y-%m-%d %H:%M"), "sources": report, "events": keep}
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    for x in report:
        print(x)
    print(f"共 {len(keep)} 筆 → {OUT}")


if __name__ == "__main__":
    main()
