# disclosure_radar

需給に直結する開示情報(大量保有報告書・変更報告書・自社株買い等)を24時間自動収集し、
タイムライン表示とDiscord通知を行う個人用システム。

- 収集・通知: GitHub Actionsで定期実行(EDINET API v2 / TDnet / Google Alerts RSS)
- データ: `data/items/YYYY-MM.jsonl` にcommit(git scraping方式)
- 閲覧: ローカルのFastAPIタイムラインUI(ポート8100)

詳細は [docs/DESIGN.md](docs/DESIGN.md) を参照。

## IPO上場予定通知

JPX「新規上場会社情報」から上場予定を集め、Discordの IPO専用チャンネル(`DISCORD_WEBHOOK_URL_IPO`)に
**上場日の前営業日 18:00 ごろ**(詳細)と**上場日 7:30 ごろ**(一覧)に通知する。設計書は
[docs/設計書_IPO通知.md](docs/設計書_IPO通知.md)、設定は `config/ipo.yml`、データは `data/ipo/`(Actionsがcommit)。

```bash
.venv/bin/python -m collector.ipo_run --no-notify --now 2026-12-17T18:00   # 送らずに payload を確認
.venv/bin/python -m collector.ipo_run --test-send 2026-12-22               # 【テスト】付きで実送信(マーカーなし)
.venv/bin/python -m backtest.ipo_outcomes                                  # 初値・上場後騰落のCSV(ローカル専用、J-Quants)
```

ローカル実行で作られた `data/ipo/` はコミットしない(`git checkout -- data/ipo` で戻す)。データはActionsだけがcommitする。

### 起動設定(cron-job.org → workflow_dispatch)

GitHub Actions の `schedule` は2026-12の実測で5〜17時間遅れるため、時刻どおりに届けるには外部cronから起動する。
`ipo.yml` の `schedule` は保険で、遅れて起動した回は時間窓の外になり通知しない(データ蓄積だけ行う)。

1. GitHub → Settings → Developer settings → Fine-grained tokens で新規作成。Repository access は
   `nanakahorii7/disclosure_radar` のみ、Permissions は **Actions: Read and write** のみ。有効期限は最長にし、期限をカレンダーに入れる
2. cron-job.org でジョブを4つ作る(タイムゾーン Asia/Tokyo、月〜金): 18:00 / 21:00 / 07:30 / 08:30
3. 各ジョブ: URL `https://api.github.com/repos/nanakahorii7/disclosure_radar/actions/workflows/ipo.yml/dispatches`、
   メソッド POST、ヘッダー `Authorization: Bearer <PAT>` / `Accept: application/vnd.github+json` /
   `X-GitHub-Api-Version: 2022-11-28`、ボディ `{"ref":"master"}`。成功時の応答は HTTP 204
4. cron-job.org の「失敗時に通知」をONにする(PAT期限切れの401に気づくため)

21:00 と 8:30 は再試行枠。18:00 / 7:30 で送れていれば `data/ipo/notified.json` のマーカーで何もしない。

### J-Quants の実測メモ

- 初値持ち越しの日は、行はあるが `O`/`C`/`Vo`/`AdjO`/`AdjC` がすべて null(554A・598A で確認)
