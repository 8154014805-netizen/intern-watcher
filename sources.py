"""各インターンサイトから求人一覧を取得して、共通の形式に変換する。

どのサイトも「新着順」の一覧ページを先頭から読み、1件ごとに次の dict を返す:
    site, site_id, url, title, company, wage_min, wage_max, wage_text,
    days_min, days_text, location, remote, occupations, tags, industry,
    published_at, summary
分からない項目は None / 空文字 / 空リストのままにする。
"""

import html
import json
import re
import time
import urllib.error
import urllib.request

USER_AGENT = "intern-watcher/0.1 (personal use; low frequency)"
REQUEST_INTERVAL_SEC = 1.5

_last_request = 0.0


def fetch(url, retries=2):
    """サーバーに負荷をかけないよう、リクエスト間に必ず間隔を空ける。"""
    global _last_request
    for attempt in range(retries + 1):
        wait = REQUEST_INTERVAL_SEC - (time.time() - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.time()
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "ja,en;q=0.8",
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as res:
                return res.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            if e.code == 404:  # 最終ページの先など
                return ""
            if attempt == retries:
                raise
            time.sleep(3 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError):
            if attempt == retries:
                raise
            time.sleep(3 * (attempt + 1))


# ---------- 共通ヘルパー ----------

def clean(s):
    if s is None:
        return ""
    s = re.sub(r"<br\s*/?>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    return re.sub(r"[ \t　]+", " ", re.sub(r"\s*\n\s*", "\n", s)).strip()


def first(pattern, text, flags=re.S):
    m = re.search(pattern, text, flags)
    return clean(m.group(1)) if m else ""


def parse_wage(text):
    """'時給1,350円〜2,000円' → (1350, 2000)。時給の記載がなければ (None, None)。"""
    if not text or "時給" not in text:
        return None, None
    part = text[text.find("時給"):]
    nums = [int(n.replace(",", "")) for n in re.findall(r"(\d[\d,]{2,})\s*円", part)[:2]]
    nums = [n for n in nums if 800 <= n <= 20000]
    if not nums:
        return None, None
    return nums[0], (nums[1] if len(nums) > 1 else None)


def parse_days(text):
    """'週3日〜' '週2日から' → 3 / 2"""
    m = re.search(r"週\s*(\d)\s*日", text or "")
    return int(m.group(1)) if m else None


def blank(site, site_id, url):
    return {
        "site": site, "site_id": str(site_id), "url": url, "title": "", "company": "",
        "wage_min": None, "wage_max": None, "wage_text": "",
        "days_min": None, "days_text": "", "location": "", "remote": None,
        "occupations": [], "tags": [], "industry": "", "published_at": None,
        "summary": "",
    }


# ---------- UT-Board ----------

UT_BASE = "https://ut-board.com"


def ut_board_page(page):
    h = fetch(f"{UT_BASE}/recruitment/search/?order=newest&page={page}")
    items = []
    for card in h.split('<article class="recruitment-card-v2"')[1:]:
        m = re.search(r'<h2 class="card-title"><a href="/recruitment/(\d+)/"[^>]*>(.*?)</a>', card, re.S)
        if not m:
            continue
        it = blank("UT-Board", m.group(1), f"{UT_BASE}/recruitment/{m.group(1)}/")
        it["title"] = clean(m.group(2))
        it["company"] = first(r'<span class="company-name">(.*?)</span>', card)
        rows = re.findall(r'<div class="info-icon"><i class="([^"]+)"></i></div>\s*<div class="overflow-1">(.*?)</div>', card, re.S)
        for icon, body in rows:
            text = clean(body)
            if "yen" in icon:
                it["wage_text"] = text
                it["wage_min"], it["wage_max"] = parse_wage(text)
            elif "clock" in icon:
                it["days_text"] = text
                it["days_min"] = parse_days(text)
            elif "briefcase" in icon:
                it["occupations"] = [s.strip() for s in text.split("/") if s.strip()]
            elif "location" in icon:
                it["location"] = re.sub(r"\s*/\s*", " / ", text)
        it["tags"] = [clean(t) for t in re.findall(r'class="(?:feature-tag|highlight-tag[^"]*)">(.*?)</a>', card, re.S)]
        it["remote"] = True if any("リモート" in t for t in it["tags"]) else None
        it["summary"] = first(r'<p class="key-points-text[^"]*">(.*?)</p>', card)
        items.append(it)
    return items


# ---------- Wantedly ----------

WANTEDLY_BASE = "https://www.wantedly.com"


def _next_data(h):
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', h, re.S)
    return json.loads(m.group(1)) if m else None


def wantedly_page(page):
    h = fetch(f"{WANTEDLY_BASE}/projects?new=true&hiringTypes=internship&order=recent&page={page}")
    data = _next_data(h)
    if not data:
        return []
    state = data["props"]["pageProps"]["__apollo"]["graphqlGatewayInitialState"]
    index = state["ROOT_QUERY"]["projectIndexPageJobPostIndex"]
    # 検索結果そのものだけを使う（ページ内の「おすすめ」枠には中途求人なども混ざるため）
    refs = []
    for key, val in index.items():
        if key.startswith("searchedJobPostsUsingOffset") and isinstance(val, dict):
            refs += [e["jobPost"]["__ref"] for e in val.get("jobPosts", [])]
    items = []
    for ref in refs:
        jp = state.get(ref)
        if not jp or not any(t.get("type") == "INTERNSHIP" for t in jp.get("hiringTypes", [])):
            continue
        it = blank("Wantedly", jp["id"], f"{WANTEDLY_BASE}/projects/{jp['id']}")
        it["title"] = jp.get("title", "")
        it["company"] = (jp.get("company") or {}).get("name", "")
        if jp.get("occupationName"):
            it["occupations"] = [jp["occupationName"]]
        it["tags"] = [t["label"] for t in jp.get("featureTags", [])]
        it["published_at"] = jp.get("publishedAt")
        body = ((jp.get("detailDescription") or {}).get("plainBody") or "")
        it["summary"] = body[:300]
        it["_search_text"] = body[:3000]
        items.append(it)
    return items


def wantedly_detail(it):
    """詳細ページから勤務地・給与・リモート可否を補完する。"""
    data = _next_data(fetch(it["url"]))
    if not data:
        return
    found = {}

    def walk(o):
        if isinstance(o, dict):
            t = o.get("__typename")
            if t in ("ProjectLocation", "Salary") and t not in found:
                found[t] = o
            if isinstance(o.get("workLocation"), str) and "workLocation" not in found:
                found["workLocation"] = o["workLocation"]
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(data)
    loc = found.get("ProjectLocation")
    if loc:
        it["location"] = loc.get("line1") or loc.get("prefecture") or ""
    sal = found.get("Salary")
    if sal:
        desc = sal.get("description") or ""
        it["wage_text"] = desc
        if sal.get("type") == "HOURLY" and sal.get("minValue"):
            it["wage_min"], it["wage_max"] = sal["minValue"], sal.get("maxValue")
        else:
            it["wage_min"], it["wage_max"] = parse_wage(desc)
    work_loc = found.get("workLocation", "")
    if not it["location"]:
        it["location"] = work_loc
    text = work_loc + " " + it["title"] + " " + " ".join(it["tags"])
    if re.search(r"(フル)?リモート|在宅", text):
        it["remote"] = True
    if not it["wage_min"]:
        it["wage_min"], it["wage_max"] = parse_wage(it.get("_search_text", ""))
    if not it["days_min"]:
        it["days_min"] = parse_days(it.get("_search_text", ""))


# ---------- InfrA ----------

INFRA_BASE = "https://www.in-fra.jp"


def infra_page(page):
    h = fetch(f"{INFRA_BASE}/long-internships?order=recent&page={page}")
    items = []
    for card in re.split(r'<a href="https://www\.in-fra\.jp/long-internships/preview/', h)[1:]:
        m = re.match(r"(\d+)", card)
        if not m:
            continue
        sid = m.group(1)
        it = blank("InfrA", sid, f"{INFRA_BASE}/long-internships/{sid}")
        it["company"] = first(r'<span class="company-name">(.*?)</span>', card)
        it["title"] = first(r'<span class="intern-title">(.*?)</span>', card)
        area = first(r'<span class="area-name">(.*?)</span>', card)
        access = " / ".join(clean(a) for a in re.findall(r'<span class="each-access">(.*?)</span>', card, re.S))
        it["location"] = " / ".join(x for x in (area, access) if x)
        job = first(r'<dd class="job-type-detail">(.*?)</dd>', card)
        it["occupations"] = [s.strip() for s in re.split(r"[、,／/]", job) if s.strip()][:4]
        it["tags"] = [s.strip() for s in first(r'<dd class="feature-detail">(.*?)</dd>', card).split("／") if s.strip()]
        details = re.findall(r'<dd class="industry-detail">(.*?)</dd>', card, re.S)
        if details:
            it["industry"] = clean(details[0])
        if len(details) > 1:
            it["days_text"] = clean(details[1]).replace("\n", " ")
            it["days_min"] = parse_days(it["days_text"])
        it["wage_min"], it["wage_max"] = parse_wage(it["title"])
        it["remote"] = True if re.search(r"リモート|在宅", it["title"] + " ".join(it["tags"])) else None
        it["summary"] = job
        items.append(it)
    # 「Pickup」枠は毎ページ同じものが出るので重複を除く
    seen, uniq = set(), []
    for it in items:
        if it["site_id"] not in seen:
            seen.add(it["site_id"])
            uniq.append(it)
    return uniq


def infra_detail(it):
    h = fetch(it["url"])

    def other(label):
        return first(rf'<div class="intern-detail-others-list-label">{label}</div>\s*<div class="intern-detail-others-list-content">(.*?)</div>', h)

    wage = other("給与")
    if wage:
        it["wage_text"] = wage
        wmin, wmax = parse_wage(wage)
        if wmin:
            it["wage_min"], it["wage_max"] = wmin, wmax
    place = other("場所")
    if place:
        it["location"] = place + (" / " + other("アクセス") if other("アクセス") else "")
    remote = re.search(r'intern-detail-conditions-list-item ([a-z-]*)">\s*<div class="intern-detail-workable-remote[^"]*">\s*リモート勤務', h)
    if remote:
        it["remote"] = remote.group(1) != "not-allowed"


# ---------- 登録 ----------

SOURCES = {
    "UT-Board": {"page": ut_board_page, "detail": None},
    "Wantedly": {"page": wantedly_page, "detail": wantedly_detail},
    "InfrA": {"page": infra_page, "detail": infra_detail},
}
