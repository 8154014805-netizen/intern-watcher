#!/usr/bin/env python3
"""インターン新着ウォッチャー

使い方:
    python3 intern_watch.py collect   # 各サイトから収集してダッシュボードを更新
    python3 intern_watch.py open      # ダッシュボードを開く（新着の基準時刻もリセット）
    python3 intern_watch.py auto      # ログイン時・スリープ解除時に launchd から呼ばれる
"""

import json
import sqlite3
import subprocess
import sys
import time
import tomllib
import traceback
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import sources  # noqa: E402

DATA = ROOT / "data"
DB_PATH = DATA / "interns.db"
STATE_PATH = DATA / "state.json"
DASHBOARD = ROOT / "dashboard.html"
TEMPLATE = ROOT / "template.html"
LOG_PATH = DATA / "watch.log"

FIELDS = ["site", "site_id", "url", "title", "company", "wage_min", "wage_max", "wage_text",
          "days_min", "days_text", "location", "remote", "occupations", "tags", "industry",
          "published_at", "summary"]
LIST_FIELDS = {"occupations", "tags"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(msg):
    DATA.mkdir(exist_ok=True)
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_config():
    with open(ROOT / "config.toml", "rb") as f:
        return tomllib.load(f)


def load_state():
    try:
        return json.loads(STATE_PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state):
    DATA.mkdir(exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2))


def db():
    DATA.mkdir(exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""
        CREATE TABLE IF NOT EXISTS postings (
            uid TEXT PRIMARY KEY,
            site TEXT, site_id TEXT, url TEXT, title TEXT, company TEXT,
            wage_min INTEGER, wage_max INTEGER, wage_text TEXT,
            days_min INTEGER, days_text TEXT, location TEXT, remote INTEGER,
            occupations TEXT, tags TEXT, industry TEXT, published_at TEXT, summary TEXT,
            first_seen TEXT, last_seen TEXT,
            baseline INTEGER DEFAULT 0   -- 初回収集で取り込んだもの（「新着」扱いしない）
        )""")
    return con


def upsert(con, it, baseline):
    uid = f"{it['site']}:{it['site_id']}"
    row = {k: (json.dumps(it[k], ensure_ascii=False) if k in LIST_FIELDS else it[k]) for k in FIELDS}
    exists = con.execute("SELECT 1 FROM postings WHERE uid=?", (uid,)).fetchone()
    if exists:
        # 詳細ページで補った値を一覧ページの空値で上書きしない
        sets = ", ".join(f"{k}=COALESCE(NULLIF(?, ''), {k})" for k in FIELDS)
        con.execute(f"UPDATE postings SET {sets}, last_seen=? WHERE uid=?",
                    [row[k] for k in FIELDS] + [now(), uid])
        return False
    t = now()
    con.execute(f"INSERT INTO postings (uid, {', '.join(FIELDS)}, first_seen, last_seen, baseline) "
                f"VALUES (?, {', '.join('?' * len(FIELDS))}, ?, ?, ?)",
                [uid] + [row[k] for k in FIELDS] + [t, t, int(baseline)])
    return True


def collect(cfg):
    c = cfg["collect"]
    con = db()
    total_new = 0
    for site in c["sites"]:
        src = sources.SOURCES[site]
        first_run = not con.execute("SELECT 1 FROM postings WHERE site=? LIMIT 1", (site,)).fetchone()
        pages = c["initial_pages"].get(site, 5) if first_run else c["max_pages"]
        new_items = []
        try:
            for page in range(1, pages + 1):
                items = src["page"](page)
                if not items:
                    break
                fresh = [it for it in items if upsert(con, it, baseline=first_run)]
                new_items += fresh
                con.commit()
                # 新着順なので、知っている求人だけのページまで来たら終わり
                if not first_run and not fresh:
                    break
        except Exception as e:
            log(f"{site}: 一覧の取得に失敗しました: {e!r}")
        # 新着分だけ詳細ページを読んで、絞り込みに使う情報を補う
        if src["detail"] and not first_run:
            for it in new_items[: c["detail_limit"]]:
                try:
                    src["detail"](it)
                    upsert(con, it, baseline=False)
                except Exception as e:
                    log(f"{site}: 詳細の取得に失敗しました {it['url']}: {e!r}")
            con.commit()
        label = "初回取り込み" if first_run else "新着"
        log(f"{site}: {label} {len(new_items)} 件")
        if not first_run:
            total_new += len(new_items)
    con.close()
    state = load_state()
    state["last_collect"] = now()
    save_state(state)
    return total_new


def build():
    """DB の中身を埋め込んだダッシュボード HTML を作る。"""
    con = db()
    rows = [dict(r) for r in con.execute("SELECT * FROM postings ORDER BY first_seen DESC, uid")]
    con.close()
    for r in rows:
        for k in LIST_FIELDS:
            r[k] = json.loads(r[k] or "[]")
        r["remote"] = None if r["remote"] is None else bool(r["remote"])
    payload = {
        "generated_at": now(),
        # これより後に見つかった求人に NEW を付ける（＝前回ダッシュボードを開いた時点）
        "new_cutoff": load_state().get("new_cutoff"),
        "postings": rows,
    }
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    DASHBOARD.write_text(TEMPLATE.read_text(encoding="utf-8").replace("/*__DATA__*/null", data), encoding="utf-8")


def unseen_count():
    """まだダッシュボードで見ていない新着の件数。"""
    seen_until = load_state().get("seen_until")
    con = db()
    q = "SELECT COUNT(*) FROM postings WHERE baseline=0" + (" AND first_seen > ?" if seen_until else "")
    n = con.execute(q, (seen_until,) if seen_until else ()).fetchone()[0]
    con.close()
    return n


def open_dashboard():
    """ダッシュボードを開く。今回 NEW と表示したものは、次回からは既読扱いになる。"""
    state = load_state()
    state["new_cutoff"] = state.get("seen_until")
    state["seen_until"] = now()
    save_state(state)
    build()
    subprocess.run(["open", str(DASHBOARD)], check=False)


def wait_for_network(timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen("https://ut-board.com/robots.txt", timeout=5).close()
            return True
        except Exception:
            time.sleep(5)
    return False


def hours_since(ts):
    if not ts:
        return float("inf")
    return (datetime.now(timezone.utc) - datetime.fromisoformat(ts)).total_seconds() / 3600


def auto(cfg):
    """launchd から 30 分おきに呼ばれる。前回の実行から間が空いていたら
    「PCを開いた」とみなし、収集してダッシュボードを開く。"""
    state = load_state()
    gap_min = hours_since(state.get("last_tick")) * 60
    state["last_tick"] = now()
    save_state(state)
    woke = gap_min >= cfg["open"]["wake_gap_minutes"]

    if hours_since(state.get("last_collect")) >= cfg["collect"]["min_interval_hours"] or woke:
        if wait_for_network():
            collect(cfg)
        else:
            log("ネットワークにつながらないため収集をスキップしました")
    build()

    if woke:
        n = unseen_count()
        log(f"PCの起動/スリープ解除を検知（{gap_min:.0f}分ぶり）。未確認の新着 {n} 件")
        if n or cfg["open"]["open_when_no_new"]:
            open_dashboard()


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "collect"
    cfg = load_config()
    try:
        if cmd == "collect":
            n = collect(cfg)
            build()
            print(f"新着 {n} 件 → {DASHBOARD}")
        elif cmd == "open":
            open_dashboard()
        elif cmd == "auto":
            auto(cfg)
        elif cmd == "build":
            build()
        else:
            print(__doc__)
    except Exception:
        log("エラー:\n" + traceback.format_exc())
        raise


if __name__ == "__main__":
    main()
