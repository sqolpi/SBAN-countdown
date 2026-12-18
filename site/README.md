# すべあなカウントダウン（仮）

## 公開手順
1. このフォルダ一式をGitHubリポジトリに置く
2. Settings → Secrets and variables → Actions に `YT_API_KEY`（YouTube Data API v3 のキー）を登録
3. Settings → Pages で `main` ブランチ / root を公開
4. Actions タブの「update-data」を手動実行（Run workflow）して初回データを作る

## データの流れ（scripts/update.py）
- 毎時7分: 追跡中の全動画の再生数を更新 → data/watch.json
- 毎日12:17(JST)以降の最初の実行: ガチャサイトの songs.json を data/snapshot.json に保存し、
  新しく「惜しい」曲を追跡に追加。サムネイルは assets/thumbs/、投稿者アイコンは assets/icons/ に保存
- 節目に到達 → data/achieved.json に「achieved: true」と確認時刻つきで移動
- 設定値は update.py の先頭（SHOW_PCT=表示基準95%, TRACK_PCT=追跡開始基準90%, SYNC_AFTER など）
