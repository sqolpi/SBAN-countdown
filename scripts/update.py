#!/usr/bin/env python3
"""すべあな界隈カウントダウン 更新スクリプト（標準ライブラリのみ）
毎時実行する。やること:
 1. 毎日 12:17(JST) 以降の最初の実行で、ガチャサイトの songs.json を data/snapshot.json に保存し、
    全動画の再生数をYouTubeから取得して、次の追跡対象を data/watch.json に追加する
      - 再生数が1300以下の動画は全て追跡（初速が速い動画を取りこぼさないため。表示はしない）
      - それ以外は、その動画自身の次の節目の90%以上
 2. 追跡中の全動画の再生数を YouTube Data API で更新（毎時）
 3. 節目に到達したら data/achieved.json へ（時刻と achieved フラグ付き。1時間で複数の節目を超えたら全て記録）
 4. ページ用に、表示対象（節目の5%以内かつあと1000再生以内）だけを data/display.json に出力
サムネイル・アイコンは、表示が近い（節目の90%以上）動画だけ assets/ に保存する。
環境変数 YT_API_KEY が必要。"""
import json, os, re, time, bisect, urllib.error, urllib.request, urllib.parse
from datetime import datetime, timezone, timedelta

JST = timezone(timedelta(hours=9))
SRC = "https://raw.githubusercontent.com/sqolpi/Imitate-gacha/main/songs.json"
DATA = os.environ.get("DATA_DIR", "data")
ASSETS = os.environ.get("ASSETS_DIR", "assets")
SYNC_AFTER = (12, 17)   # ガチャサイトの更新時刻
SHOW_PCT = 95           # ページに表示する「惜しい」の基準（節目の何%以上）
SHOW_CAP = 1000         # さらに「あと何再生以内」か（節目の5%がこれを超える大きな節目は、こちらを優先）
TRACK_PCT = 90          # 追跡を始める基準。1日で一気に伸びる曲を取りこぼさないため少し広め
TRACK_ALL_MAX = 1300    # 再生数がこれ以下の動画は、節目に近くなくても全て追跡する（初速が速い動画の取りこぼし防止）
MISS_LIMIT = 72         # YouTubeから取得できない状態がこの回数(=約3日)続いたら追跡をやめる
MILESTONES = sorted({100, 132, 500, 1000, 1320, 5000, 13200, 132000} | set(range(10000, 50000001, 10000)))
VID_RE = re.compile(r"(?:youtu\.be/|youtube\.com/(?:watch\?(?:[^#]*&)?v=|shorts/|embed/|live/))([\w-]{11})")

def next_milestone(v):
    i = bisect.bisect_right(MILESTONES, v)
    return MILESTONES[i] if i < len(MILESTONES) else None

def near(v, n, pct): return v * 100 >= n * pct

def crossed(old_n, v):   # old_n 以上 v 以下の節目（1回の確認で飛び越えた節目を全部拾う）
    return MILESTONES[bisect.bisect_left(MILESTONES, old_n):bisect.bisect_right(MILESTONES, v)]

def keep_tracking(v, n): return v <= TRACK_ALL_MAX or (n is not None and near(v, n, TRACK_PCT))

def shown(v, n): return 0 < n - v <= min(n * (100 - SHOW_PCT) / 100, SHOW_CAP)

def read(name, default):
    try:
        with open(f"{DATA}/{name}", encoding="utf-8") as f: return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError): return default

def write(name, obj, compact=False):
    os.makedirs(DATA, exist_ok=True)
    with open(f"{DATA}/{name}", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":") if compact else None, indent=None if compact else 1)

def http_bytes(url, tries=4):
    for t in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "subeana-countdown"}), timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            e.detail = " ".join(e.read().decode("utf-8", "replace").split())[:600]   # 1行にまとめる
            print(f"::error::HTTP {e.code} ({urllib.parse.urlsplit(url).netloc}): {e.detail}")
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
def yt_hint(detail):
    d = detail.lower()
    if "api key not valid" in d or "api_key_invalid" in d or "keyinvalid" in d:
        return "APIキーが無効です。Secretに貼ったのがAPIキーの値そのもの（AIzaで始まる39文字）か、削除・再作成していないか確認してください。"
    if "referer" in d or "referrer" in d:
        return "キーに「HTTPリファラー」制限がかかっています。Google Cloudでキーの制限を「なし」か「APIの制限のみ」に変更してください。"
    if "ip address" in d or "ip_address" in d:
        return "キーにIPアドレス制限がかかっています。制限を外してください。"
    if "has not been used" in d or "accessnotconfigured" in d or "service_disabled" in d or "is disabled" in d:
        return "YouTube Data API v3 が有効化されていません。Google Cloudの「APIとサービス → ライブラリ」で有効にしてください。"
    if "quota" in d:
        return "APIの無料枠（1日10,000ユニット）を使い切っています。翌日（太平洋時間0時）にリセットされます。"
    if "invalid" in d and "field" in d:
        return "リクエストの形式エラーです（スクリプト側の問題）。この行をそのまま開発者に知らせてください。"
    return ""

def yt_get(path, params):
    key = os.environ.get("YT_API_KEY", "").strip()
    if not key: raise SystemExit("::error::YT_API_KEY が空です。Settings → Secrets and variables → Actions の Repository secrets に登録してください。")
    if not (key.startswith("AIza") and len(key) == 39):
        print(f"::warning::YT_API_KEY の形式が通常と違います（長さ {len(key)} 文字）。APIキーの値だけを貼っているか確認してください。")
    params["key"] = key
    try:
        return http_json(f"https://www.googleapis.com/youtube/v3/{path}?" + urllib.parse.urlencode(params))
    except urllib.error.HTTPError as e:
        raise SystemExit(f"::error::YouTube APIエラー {e.code}: {yt_hint(getattr(e, 'detail', ''))} / 詳細: {getattr(e, 'detail', '')}")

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

FRESH = {}   # その実行の日次取り込みで取得した {動画ID: 再生数など}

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

    for w in watch:                                     # タイトル・作者・動画の位置の変更を反映
        s = songs.get(w["id"])
        if s:
            w["title"], w["author"], w["cnt"] = s["title"], s["author"], len(s["vids"])
            if w["vid"] in s["vids"]: w["idx"] = s["vids"].index(w["vid"]) + 1
    # 複数URLの曲も「動画ごと」に判定する: 全動画の再生数を取得し、その動画自身の次の節目に近いものを追跡に加える
    # （APIの view がどの動画の値かに左右されない。全動画の取得は約140リクエスト/日）
    stats = yt_videos(list(dict.fromkeys(v for s in songs.values() for v in s["vids"])))
    FRESH.update(stats)                                 # 直後の毎時チェックで同じ動画を二重に取得しない
    seen = {w["vid"] for w in watch}
    added = 0
    for sid, s in songs.items():
        for i, v in enumerate(s["vids"]):
            st = stats.get(v)
            if not st or v in seen: continue
            n = next_milestone(st["views"])
            if not n or not keep_tracking(st["views"], n): continue   # 1300以下は全部 / それ以外は節目の90%以上
            watch.append({"id": sid, "title": s["title"], "author": s["author"], "vid": v, "ch": st["ch"],
                          "idx": i + 1, "cnt": len(s["vids"]), "n": n, "views": st["views"], "added": today, "miss": 0})
            seen.add(v); added += 1
    print(f"ガチャ側 {src.get('updated')} を保存。新しく追跡: {added}曲")
    return added

def ensure_assets(watch, channels):
    # 追跡は数千本になるため、表示が近い（節目の90%以上）動画だけ画像とチャンネル情報を用意する
    watch = [w for w in watch if near(w["views"], w["n"], TRACK_PCT)]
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
    vids = [w["vid"] for w in watch]
    stats = {v: FRESH[v] for v in vids if v in FRESH}
    stats.update(yt_videos([v for v in vids if v not in FRESH]))
    if not stats and len(watch) >= 5: raise SystemExit("再生数を1本も取得できません。上書きしません。")
    stamp = now.isoformat(timespec="minutes")
    done = {(a["vid"], a["n"]) for a in achieved}
    keep = []
    for w in watch:
        st = stats.get(w["vid"])
        if not st:
            w["miss"] = w.get("miss", 0) + 1
            if w["miss"] < MISS_LIMIT: keep.append(w)
            continue
        v = st["views"]; w["miss"] = 0; w["views"] = v
        if v >= w["n"]:
            for m in crossed(w["n"], v):                # 1時間で複数の節目を超えた場合も全て記録
                if (w["vid"], m) in done: continue      # 再生数の補正で再通過しても二重に記録しない
                achieved.insert(0, {k: w.get(k) for k in ("id", "title", "author", "vid", "ch", "idx", "cnt")} |
                                {"n": m, "views": v, "achieved": True, "achieved_at": stamp})
                done.add((w["vid"], m)); print(f"達成: {w['title']} {m}再生")
            w["n"] = next_milestone(v)                  # 次の節目へ。条件を満たす間は追跡を続ける
        if w["n"] and keep_tracking(v, w["n"]): keep.append(w)
    return keep

def main(now=None):
    now = now or datetime.now(JST)
    FRESH.clear()
    watch = read("watch.json", {}).get("items", [])
    achieved = read("achieved.json", {}).get("items", [])
    channels = read("channels.json", {})
    daily_sync(now, watch, channels)
    watch = hourly_check(now, watch, achieved)
    ensure_assets(watch, channels)
    watch.sort(key=lambda w: (w["n"], w["n"] - w["views"]))
    stamp = now.isoformat(timespec="minutes")
    disp = [w for w in watch if shown(w["views"], w["n"])]
    write("watch.json", {"updated": stamp, "items": watch}, compact=True)          # 追跡の全件（スクリプト用）
    write("display.json", {"updated": stamp, "show_pct": SHOW_PCT, "show_cap": SHOW_CAP, "items": disp}, compact=True)  # ページ用（表示対象のみ）
    write("achieved.json", {"updated": stamp, "items": achieved})
    write("channels.json", channels)
    low = sum(w["views"] <= TRACK_ALL_MAX for w in watch)
    print(f"追跡中 {len(watch)}本（うち{TRACK_ALL_MAX}再生以下 {low}本） / 表示対象 {len(disp)}本 / 達成の記録 {len(achieved)}件")

if __name__ == "__main__":
    main()
