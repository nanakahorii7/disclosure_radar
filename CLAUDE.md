# disclosure_radar

需給系開示(大量保有報告書・自社株買い等)の自動収集+Discord通知。設計は `docs/DESIGN.md`。
収集・通知はGitHub Actions、閲覧UIはローカル(ポート8100)。

## 環境の制約(必ず守る)

- **ローカルの `.venv` は Python 3.9**(`/usr/local/bin/python3.9` で作成。Anthropic SDKが3.7で動かないため
  2026-11に作り直した。旧環境は `.venv37_old`)。既存コードとの互換のため、ウォルラス演算子(`:=`)や
  組み込みジェネリクスの型注釈(`list[str]`)は使わない。GitHub Actions側は3.11で実行される
- `anthropic` SDKは `<1` に固定(1.xはPython 3.10以上が必要)
- **`brew install` は使わない**。ツールが必要なら公式バイナリの直接配置を提案する
- `.env` に `EDINET_API_KEY` / `DISCORD_WEBHOOK_URL` / `DISCORD_WEBHOOK_URL_PTS` /
  `ANTHROPIC_API_KEY` / `DISCORD_WEBHOOK_URL_IR` / `DISCORD_WEBHOOK_URL_IPO` / `JQUANTS_API_KEY`(バックテストのみ)。コミットに含めない
  (Actions側は同名のリポジトリsecret。`JQUANTS_API_KEY` はsecretに入れない)

## プロジェクトの約束事

- コミット・PRは `jp-pr-workflow` スキルの運用(featureブランチ + 日本語コミット)。デフォルトブランチは `master`
- `data/items/*.jsonl` はGitHub Actionsがcommitする。**ローカル作業の前に必ず `git pull`**
- 収集のローカル実行: `.venv/bin/python -m collector.run`(手動確認・過去日の穴埋め用)
- 通知を出したくないテストは `--no-notify` を付ける
- 引け後IR×PTS上昇の通知は別パイプライン: `.venv/bin/python -m collector.pts_run`
  (設計書 `docs/設計書_引け後IR_PTS通知.md`、設定 `config/pts.yml`、Actions `.github/workflows/pts.yml`)。
  **株探のスクレイピングを含むので `Crawl-delay: 3` を守り、User-Agentを必ず付ける**
- Google Alerts取り込み、閲覧UI(フェーズ2)は未実装。フェーズ計画はDESIGN.md §11
- 好材料IR通知は別パイプライン: `.venv/bin/python -m collector.ir_run`(`--no-notify` / `--max N` /
  `--backfill FROM:TO [--yes]`)。設計書 `docs/設計書_好材料IR通知.md`、設定 `config/ir.yml`、
  Actions `.github/workflows/ir.yml`、判定結果 `data/ir_judgments/`。Claudeのモデルは `claude-haiku-5-5`
  (`fallbacks`・`temperature`・`thinking` を送らない)。PDF本文と株価は `cache/`(gitignore)
- 好材料IRのバックテスト: `.venv/bin/python -m backtest.ir_backtest --from 2026-10-17 --to 2027-01-16`
- IPO上場予定通知は別パイプライン: `.venv/bin/python -m collector.ipo_run`(`--no-notify` / `--now YYYY-MM-DDTHH:MM` /
  `--test-send YYYY-MM-DD`)。設計書 `docs/設計書_IPO通知.md`、設定 `config/ipo.yml`、Actions `.github/workflows/ipo.yml`、
  データ `data/ipo/`。**本命の起動は cron-job.org からの workflow_dispatch**(Actionsのscheduleは5〜17時間遅れるので保険)。
  通知先は `DISCORD_WEBHOOK_URL_IPO` だけ(他のWebhookにフォールバックしない)。後計算は `python -m backtest.ipo_outcomes`(ローカル専用)
