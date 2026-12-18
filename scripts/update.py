#!/usr/bin/env python3
"""すべあなカウントダウン 更新スクリプト（標準ライブラリのみ）
毎時実行する。やること:
 1. 毎日 12:17(JST) 以降、ガチャサイトの songs.json を data/snapshot.json に保存し、
    新しく「惜しい」曲が増えていれば data/watch.json に追加（サムネ・アイコンも保存）
 2. watch.json の全動画の再生数を YouTube Data API で更新
 3. 節目に到達したものは data/achieved.json へ（時刻と achieved フラグ付き）
環境変数 YT_API_KEY が必要。"""
import json, os, re, time, bisect, urllib.error, urllib.request, urllib.parse
from datetime import datetime, timezone, timedelta

JST = timezone(timedelta(hours=9))
SRC = "https://raw.githubusercontent.com/sqolpi/Imitate-gacha/main/songs.json"
DATA = os.environ.get("DATA_DIR", "data")
ASSETS = os.environ.get("ASSETS_DIR", "assets")
SYNC_AFTER = (12, 17)   # ガチャサイトの更新時刻
SHOW_PCT = 95           # ページに表示する「惜しい」の基準（節目の何%以上）
TRACK_PCT = 90          # 追跡を始める基準。1日で一気に伸びる曲を取りこぼさないため少し広め
MISS_LIMIT = 72         # YouTubeから取得できない状態がこの回数(=約3日)続いたら追跡をやめる
MILESTONES = sorted({100, 132, 500, 1000, 1320, 5000, 13200, 132000} | set(range(10000, 50000001, 10000)))
VID_RE = re.compile(r"(?:youtu\.be/|youtube\.com/(?:watch\?(?:[^#]*&)?v=|shorts/|embed/|live/))([\w-]{11})")

def next_milestone(v):
    i = bisect.bisect_right(MILESTONES, v)
    return MILESTONES[i] if i < len(MILESTONES) else None

def near(v, n, pct): return v * 100 >= n * pct

def read(name, default):
    try:
        with open(f"{DATA}/{name}", encoding="utf-8") as f: return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError): return default

def write(name, obj):
    os.makedirs(DATA, exist_ok=True)
    with open(f"{DATA}/{name}", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)

def http_bytes(url, tries=4):
    for t in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "subeana-countdown"}), timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:500]
            print(f"::error::HTTP {e.code} ({urllib.parse.urlsplit(url).netloc}): {body}")
            if (e.code < 500 and e.code != 429) or t == tries - 1: raise   # 4xxは待っても直らないのですぐ止める
            time.sleep(3 * (t + 1))
        except Exception:
            if t == tries - 1: raise
            time.sleep(3 * (t + 1))

def http_json(url): return json.loads(http_bytes(url))

def download(url, path):
    try:
        data = http_bytes(url, tries=2)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f: f.write(data)
        return True
    except Exception as e:
        print(f"::warning::画像の保存に失敗 {url}: {e}")
        return False

# ---------- YouTube Data API ----------
def yt_get(path, params):
    key = os.environ.get("YT_API_KEY", "").strip()
    if not key: raise SystemExit("::error::YT_API_KEY が空です。Settings → Secrets and variables → Actions の Repository secrets に登録してください。")
    params["key"] = key
    return http_json(f"https://www.googleapis.com/youtube/v3/{path}?" + urllib.parse.urlencode(params))

def yt_videos(ids):
    out = {}
    for i in range(0, len(ids), 50):
        d = yt_get("videos", {"part": "snippet,statistics", "id": ",".join(ids[i:i+50]),
                              "fields": "items(id,snippet(channelId),statistics(viewCount))"})
        for it in d.get("items", []):
            vc = it.get("statistics", {}).get("viewCount")
            if vc is not None: out[it["id"]] = {"views": int(vc), "ch": it["snippet"]["channelId"]}
    return out

def yt_channels(ids):
    out = {}
    for i in range(0, len(ids), 50):
        d = yt_get("channels", {"part": "snippet", "id": ",".join(ids[i:i+50]),
                                "fields": "items(id,snippet(title,thumbnails(default(url),medium(url))))"})
        for it in d.get("items", []):
            th = it["snippet"].get("thumbnails", {})
            out[it["id"]] = {"name": it["snippet"]["title"], "src": (th.get("medium") or th.get("default") or {}).get("url", "")}
    return out

# ---------- 1) 毎日: ガチャサイトのデータ取り込み → 新しく惜しい曲を追加 ----------
def daily_sync(now, watch, channels):
    old = read("snapshot.json", None)
    today = now.strftime("%Y-%m-%d")
    if old and old.get("updated") == today: return 0
    if old and (now.hour, now.minute) < SYNC_AFTER: return 0
    raw = http_bytes(SRC); src = json.loads(raw)
    if old and src.get("updated") == old.get("updated"):
        print("ガチャ側がまだ更新されていません（次回やり直し）"); return 0
    col = {c: i for i, c in enumerate(src["columns"])}
    songs = {}
    for r in src["songs"]:
        if r[col["hidden"]]: continue                  # 削除/非公開/要注意の曲は対象外
        vids = list(dict.fromkeys(m.group(1) for u in r[col["urls"]] if (m := VID_RE.search(u))))
        if vids: songs[r[col["id"]]] = {"title": r[col["title"]], "author": r[col["author"]], "vids": vids, "views": r[col["views"]]}
    if len(songs) < 4000: raise SystemExit(f"曲数が少なすぎます({len(songs)})。保存しません。")
    os.makedirs(DATA, exist_ok=True)
    with open(f"{DATA}/snapshot.json", "wb") as f: f.write(raw)   # そのまま保存（差分が見やすい）

    for w in watch:                                     # タイトル・作者の変更を反映
        s = songs.get(w["id"])
        if s: w["title"], w["author"] = s["title"], s["author"]
    watched = {w["id"] for w in watch}
    cands = {}
    for sid, s in songs.items():
        if sid in watched or s["views"] < 1: continue
        n = next_milestone(s["views"])
        if n and near(s["views"], n, TRACK_PCT): cands[sid] = s
    stats = yt_videos(list(dict.fromkeys(v for s in cands.values() for v in s["vids"])))
    added = 0
    for sid, s in cands.items():
        # APIの再生数は複数URLのどれか不明なため、YouTubeの実数が一番近い動画を追跡対象にする
        have = [v for v in s["vids"] if v in stats]
        if not have: continue
        vid = min(have, key=lambda v: abs(stats[v]["views"] - s["views"]))
        if len(have) > 1:   # 複数URLの曲は、どれを選んだかログに残す
            print(f"曲ID {sid} {s['title']}: API値 {s['views']} / " + ", ".join(f"{v}={stats[v]['views']}" for v in have) + f" → {vid} を採用")
        real = stats[vid]["views"]; n = next_milestone(real)
        if not n or not near(real, n, TRACK_PCT): continue
        watch.append({"id": sid, "title": s["title"], "author": s["author"], "vid": vid, "ch": stats[vid]["ch"],
                      "n": n, "views": real, "snap": s["views"], "added": today, "checked": now.isoformat(timespec="minutes"), "miss": 0})
        added += 1
    print(f"ガチャ側 {src.get('updated')} を保存。新しく追跡: {added}曲")
    return added

def ensure_assets(watch, channels):
    need = sorted({w["ch"] for w in watch} - set(channels))
    if need:
        for k, v in yt_channels(need).items(): channels[k] = v
    for w in watch:                                     # 足りない画像だけ保存（失敗しても次回再挑戦）
        p = f"{ASSETS}/thumbs/{w['vid']}.jpg"
        if not os.path.exists(p): download(f"https://i.ytimg.com/vi/{w['vid']}/mqdefault.jpg", p)
        c = channels.get(w["ch"])
        ip = f"{ASSETS}/icons/{w['ch']}.jpg"
        if c and c.get("src") and not os.path.exists(ip): download(c["src"], ip)

# ---------- 2) 毎時: 追跡中の再生数を更新・達成判定 ----------
def hourly_check(now, watch, achieved):
    if not watch: return []
    stats = yt_videos([w["vid"] for w in watch])
    if not stats and len(watch) >= 5: raise SystemExit("再生数を1本も取得できません。上書きしません。")
    stamp = now.isoformat(timespec="minutes")
    keep = []
    for w in watch:
        st = stats.get(w["vid"])
        if not st:
            w["miss"] = w.get("miss", 0) + 1
            if w["miss"] < MISS_LIMIT: keep.append(w)
            continue
        w["miss"] = 0; w["views"] = st["views"]; w["checked"] = stamp
        if st["views"] >= w["n"]:
            achieved.insert(0, {k: w[k] for k in ("id", "title", "author", "vid", "ch", "n")} |
                            {"views": st["views"], "achieved": True, "achieved_at": stamp})
            print(f"達成: {w['title']} {w['n']}再生")
        else:
            keep.append(w)
    return keep

def main(now=None):
    now = now or datetime.now(JST)
    watch = read("watch.json", {}).get("items", [])
    achieved = read("achieved.json", {}).get("items", [])
    channels = read("channels.json", {})
    daily_sync(now, watch, channels)
    ensure_assets(watch, channels)
    watch = hourly_check(now, watch, achieved)
    watch.sort(key=lambda w: (w["n"], w["n"] - w["views"]))
    stamp = now.isoformat(timespec="minutes")
    write("watch.json", {"updated": stamp, "show_pct": SHOW_PCT, "items": watch})
    write("achieved.json", {"updated": stamp, "items": achieved})
    write("channels.json", channels)
    shown = sum(near(w["views"], w["n"], SHOW_PCT) for w in watch)
    print(f"追跡中 {len(watch)}本（表示対象 {shown}本） / 達成の記録 {len(achieved)}件")

if __name__ == "__main__":
    main()
