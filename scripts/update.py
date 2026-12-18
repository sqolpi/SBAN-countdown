#!/usr/bin/env python3
"""節目カウントダウン用データの更新スクリプト（標準ライブラリのみ）
  - 毎日12:30(JST)以降: ガチャサイトの songs.json を取り込み data/catalog.json を作る
  - 毎回: YouTube Data API で現在の再生数を取得し data/near.json / achieved.json を作る
環境変数 YT_API_KEY が必要。"""
import json, os, re, sys, time, bisect, urllib.request, urllib.parse
from datetime import datetime, timezone, timedelta

JST = timezone(timedelta(hours=9))
SRC = "https://raw.githubusercontent.com/sqolpi/Imitate-gacha/main/songs.json"
DATA = os.environ.get("DATA_DIR", "data")
REFRESH_AFTER = (12, 30)          # ガチャサイトは毎日12:17更新
THRESHOLD_PCT = 95                 # 節目の95%以上
KEEP_ACHIEVED_DAYS = 7
MILESTONES = sorted({100, 132, 500, 1000, 1320, 5000, 13200, 132000} | set(range(10000, 50000001, 10000)))
VID_RE = re.compile(r"(?:youtu\.be/|youtube\.com/(?:watch\?(?:[^#]*&)?v=|shorts/|embed/|live/))([\w-]{11})")

def next_milestone(v):
    i = bisect.bisect_right(MILESTONES, v)
    return MILESTONES[i] if i < len(MILESTONES) else None

def read(name, default):
    try:
        with open(f"{DATA}/{name}", encoding="utf-8") as f: return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError): return default

def write(name, obj):
    os.makedirs(DATA, exist_ok=True)
    with open(f"{DATA}/{name}", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))

def http_json(url, tries=4):
    for t in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "milestone-site"}), timeout=60) as r:
                return json.load(r)
        except Exception as e:
            if t == tries - 1: raise
            time.sleep(3 * (t + 1))

# ---------- 1) カタログ（ガチャサイトのデータ） ----------
def refresh_catalog(now):
    old = read("catalog.json", None)
    today = now.strftime("%Y-%m-%d")
    due = old is None or (old.get("source_updated") != today and (now.hour, now.minute) >= REFRESH_AFTER)
    if not due: return old
    try:
        src = http_json(SRC)
        col = {c: i for i, c in enumerate(src["columns"])}
        songs = []
        for r in src["songs"]:
            if r[col["hidden"]]: continue          # 削除/非公開/要注意の曲は載せない
            vids = list(dict.fromkeys(m.group(1) for u in r[col["urls"]] if (m := VID_RE.search(u))))
            if vids: songs.append({"id": r[col["id"]], "title": r[col["title"]], "author": r[col["author"]], "vids": vids})
        if len(songs) < 4000: raise ValueError(f"曲数が少なすぎます ({len(songs)})")
    except Exception as e:
        print(f"::warning::カタログ更新に失敗: {e}")
        if old: return old
        raise
    cat = {"source_updated": src.get("updated"), "songs": songs}
    write("catalog.json", cat)
    print(f"カタログ更新: {len(songs)}曲 (ガチャ側 {src.get('updated')})")
    return cat

# ---------- 2) YouTube Data API ----------
def yt_get(path, params):
    params["key"] = os.environ["YT_API_KEY"]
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
            out[it["id"]] = {"name": it["snippet"]["title"], "icon": (th.get("medium") or th.get("default") or {}).get("url", "")}
    return out

# ---------- 3) 組み立て ----------
def build(cat, stats, prev_near, achieved, now):
    near, cur = [], {}
    for s in cat["songs"]:
        for i, v in enumerate(s["vids"]):
            st = stats.get(v)
            if not st: continue
            cur[(s["id"], v)] = st["views"]
            n = next_milestone(st["views"])
            if n and st["views"] >= 1 and st["views"] * 100 >= n * THRESHOLD_PCT:
                near.append({"id": s["id"], "title": s["title"], "author": s["author"], "vid": v, "ch": st["ch"],
                             "views": st["views"], "n": n, "idx": i + 1, "cnt": len(s["vids"])})
    # 前回「あと少し」だった動画が節目を超えていたら達成として記録
    known = {(a["vid"], a["n"]) for a in achieved}
    for p in prev_near:
        v = cur.get((p["id"], p["vid"]))
        if v is not None and v >= p["n"] and (p["vid"], p["n"]) not in known:
            achieved.append({**p, "views": v, "at": now.isoformat(timespec="minutes")})
    limit = (now - timedelta(days=KEEP_ACHIEVED_DAYS)).isoformat(timespec="minutes")
    achieved = [a for a in achieved if a["at"] >= limit]
    near.sort(key=lambda x: x["n"] - x["views"])
    return near, achieved

def main():
    now = datetime.now(JST)
    cat = refresh_catalog(now)
    vids = list(dict.fromkeys(v for s in cat["songs"] for v in s["vids"]))
    stats = yt_videos(vids)
    print(f"再生数取得: {len(stats)}/{len(vids)}本")
    if len(stats) < len(vids) * 0.5: raise SystemExit("取得できた動画が少なすぎます。上書きしません。")
    prev = read("near.json", {}).get("items", [])
    near, achieved = build(cat, stats, prev, read("achieved.json", {}).get("items", []), now)
    channels = read("channels.json", {})
    need = sorted({x["ch"] for x in near + achieved} - set(channels))
    if need: channels.update(yt_channels(need)); write("channels.json", channels)
    for x in near + achieved:
        c = channels.get(x["ch"], {}); x["chname"] = c.get("name", ""); x["icon"] = c.get("icon", "")
    stamp = now.isoformat(timespec="minutes")
    write("near.json", {"updated": stamp, "source_updated": cat.get("source_updated"), "items": near})
    write("achieved.json", {"updated": stamp, "items": achieved})
    print(f"もうすぐ節目: {len(near)}本 / 最近の達成: {len(achieved)}本")

if __name__ == "__main__":
    main()
