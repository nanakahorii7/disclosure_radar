# 好材料IR通知 設計書

- 作成日: 2026-11-16
- 対象読者: この設計書を読んで実装するAIエージェント
- 前提: 実装者はこの設計書と、ここで参照する既存ファイル以外の文脈を持たない
- 対象リポジトリ: `~/Claude_Project/disclosure_radar`(既存。public、デフォルトブランチ `master`)

## 1. 目的と背景

TDnetに出る適時開示のうち、**株価が上がりそうな好材料**(業績の上方修正、大口受注、増配、自社株買い、TOBへの賛同など)を自動で選び、銘柄名とIRの要点をDiscordに通知する。用途は**翌営業日の寄り付きまでに材料を把握すること**。PTSで動くか、寄り前に注文を入れるかの判断材料にする。売買判断はユーザーが自分で行い、このツールは売買を推奨しない。

裏にあるトレード仮説は「本文の数字まで見て強い好材料と判定できたIRは、翌営業日の寄り付きでギャップアップする」。タイトルだけでは判定できない(「業績予想の修正に関するお知らせ」は上方修正と下方修正が同じタイトル)ので、本文PDFをClaudeに読ませて判定する。

**通知は少なく、強いものに絞る**のが原則。迷ったら通知しない側に倒す(強度2未満は通知しない、判定できない書類は通知しない)。また、GitHub Actionsのcronは実測で数時間遅れることがあるので、**遅れても取りこぼさないこと**を速さより優先する。

## 2. 用語定義

| 用語 | 定義 |
|---|---|
| 適時開示 / IR | 上場会社がTDnetに出す開示書類。1件=1PDF。本書では「IR」と呼ぶ |
| TDnet ID | やのしんWEB-APIの `Tdnet.id`(例: `"1296317"`)。IRを一意に識別する。保存時は `"tdnet:1296317"` |
| 銘柄コード(4桁) | 5桁の `company_code` の先頭4文字。`"50180"`→`"5018"`、`"418A0"`→`"418A"` |
| 候補 | タイトルのキーワード判定(§5.2)を通ったIR。Claudeに読ませる対象 |
| 判定 | Claudeが本文から出す結果。`judgement`(positive/negative/neutral)+`strength`(1〜3)+要約 |
| 強度(strength) | 株価への影響の大きさ。1=小、2=中、3=大。符号は持たない(下方修正も強度で大きさを表す)。基準は§5.4 |
| 通知対象 | `judgement == "positive"` かつ `strength >= notify_min_strength`(既定2)のIR |
| 営業日 | 東証の取引日。バックテストでは「J-Quantsの `/equities/bars/daily?date=` が1行以上返る日」と定義する |
| 引け後IR | 営業日の15:30以降、非営業日、または営業日の9:00より前に公表されたIR。株価の反応は次の寄り付きに出る |
| ざら場IR | 営業日の9:00以上15:30未満に公表されたIR(昼休み11:30〜12:30も含む)。公表当日に反応が出てしまう |
| ギャップ(gap) | `反応日の始値 ÷ 基準日の終値 − 1`。定義は§9.3 |
| バックフィル | 過去日のIRをまとめて判定してデータを作ること(§5.7)。通知はしない |

## 3. スコープ

### やること

- やのしんWEB-APIからTDnetの開示一覧を取得し、タイトルのキーワードで候補を絞る
- 候補のPDFを取得してテキストを抜き出し、Claude APIで「好材料か・強さ・要約」を判定する
- 通知対象をDiscordの専用チャンネルに送る(1IR=1embed)
- 判定結果を全件 `data/ir_judgments/YYYY-MM.jsonl` に保存する(通知しなかったものも含む。重複判定の防止とバックテスト用)
- GitHub Actionsで30分ごとに実行する
- 直近30日分のバックフィルと、翌日の値動きを測るバックテストスクリプト

### やらないこと

- 売買の推奨・自動発注
- 決算短信の本体、決算説明資料、月次売上の判定(§5.2で除外)
- 株価・PTS・売買代金を通知に載せること(既存のPTS通知とは別機能。今回は混ぜない)
- 既存の `collector/run.py`(EDINET)、`collector/pts_run.py`(PTS)、`notify.send_discord`、`notify.send_pts_alerts`、`tdnet.fetch_after_close` の変更。**既存パイプラインには触らない**
- 閲覧UI、Google Alerts
- PDF本文をgitにコミットすること(publicリポジトリなので本文は残さない。要約だけ保存する)

※ 本機能はHTTPサーバも画面も持たないので、API設計・UI設計の章は無い(章番号7・8は欠番。他の章からの参照番号を変えないためにそのままにしている)。

## 4. データ設計

### 4.1 データソース一覧

| ソース | 取得方法 | 認証 | 制約・注意 |
|---|---|---|---|
| TDnet開示一覧 | `GET https://webapi.yanoshin.jp/webapi/tdnet/list/YYYYMMDD.json?limit=3000` | 不要 | 1日分。新しい順に返る。**決算ピーク日は2,200件超**(2026-11-13は2,232件を実測)ので `limit=3000` にする(既存 `tdnet.py` の `LIMIT=1000` だと切れる)。2025年の日付も取得できる |
| TDnet PDF | 一覧の `document_url` から `rd.php?` より後ろを取り出した `https://www.release.tdnet.info/inbs/XXXX.pdf` を直接GET | 不要 | **公開から約40日で404になる**(2026-11-29時点で10/20分まで404、10/21分以降は200を実測)。1ファイル100〜300KB。リクエスト間は1秒空ける |
| Claude API | Anthropic Python SDK `anthropic`(`>=0.125,<1`) | 環境変数 `ANTHROPIC_API_KEY` | モデルと費用は§4.4。SDKは429/5xx/接続エラーを自動で2回リトライする |
| Discord | Webhook `POST`(`DISCORD_WEBHOOK_URL_IR`) | URL自体が秘密 | 1メッセージにembedは10個まで。429のときは `retry_after` 秒待つ |
| J-Quants(バックテストのみ) | v2 `GET https://api.jquants.com/v2/equities/bars/daily?date=YYYY-MM-DD` | ヘッダー `x-api-key: $JQUANTS_API_KEY` | ローカル実行だけで使う(Actionsでは使わない)。1日分の全銘柄(約4,400行)が1回で返る。**休場日は空リスト**(エラーではない)。銘柄コードは5桁。調整済みの `AdjO`/`AdjC` を使う。東証以外の単独上場銘柄は存在しない |

TDnet一覧の1要素(`items[i]["Tdnet"]`)の実例:

```json
{"id": "1285663", "pubdate": "2026-10-15 20:00:00", "company_code": "80310",
 "company_name": "三井物産", "title": "（経過開示）Penske Corporationと共同での…",
 "document_url": "https://webapi.yanoshin.jp/rd.php?https://www.release.tdnet.info/inbs/140120261015551440.pdf",
 "markets_string": "東名札福", "url_xbrl": null, "update_history": null}
```

`markets_string` は上場している取引所の頭文字(`東`/`名`/`札`/`福`)の連結。`"名"` だけなら名証単独上場。

### 4.2 スキーマ定義

#### 4.2.1 判定レコード(`data/ir_judgments/YYYY-MM.jsonl`、1行1IR)

月の振り分けは `published_at` の年月(既存の `normalize._month_of` がそのまま使える)。判定に回したIRは、通知したかどうか・判定できたかどうかに関係なく全件1行書く。**同じ `id` の行は2行目を書かない。**

| フィールド | 型 | null | 意味 | 実例 |
|---|---|---|---|---|
| `id` | str | 不可 | `"tdnet:" + Tdnet.id` | `"tdnet:1285625"` |
| `code` | str | 不可 | 4桁コード | `"9215"` |
| `company` | str | 不可 | 会社名(`html.unescape` 済み) | `"Ｇ－ＣａＳｙ"` |
| `title` | str | 不可 | IRタイトル(`html.unescape` 済み) | `"業績予想の修正に関するお知らせ"` |
| `url` | str | 不可 | PDFの直接URL(`rd.php?` を外したもの) | `"https://www.release.tdnet.info/inbs/140120261008548131.pdf"` |
| `markets` | str | 不可 | `markets_string` | `"東"` |
| `published_at` | str | 不可 | ISO 8601(JST) | `"2026-10-15T17:00:00+09:00"` |
| `matched_category` | str | 不可 | キーワード判定でヒットしたカテゴリ(§5.2) | `"earnings_revision"` |
| `status` | str | 不可 | `"judged"`(判定できた)/`"skipped"`(判定できなかった) | `"judged"` |
| `skip_reason` | str | 可 | `status=="skipped"` の理由。§10 の一覧のどれか | `null` |
| `judgement` | str | 可 | `"positive"`/`"negative"`/`"neutral"`。skipped は null | `"positive"` |
| `category` | str | 可 | Claudeの分類(§5.3のenum) | `"earnings_revision"` |
| `strength` | int | 可 | 1〜3 | `2` |
| `strength_source` | str | 可 | `"rule"`(§5.4のルールで計算)/`"llm"`(Claudeの値をそのまま採用) | `"rule"` |
| `summary` | str | 可 | IRの要点(120字以内) | `"通期予想を修正。営業損失は1.33億円→0.50億円に縮小…"` |
| `key_numbers` | list[str] | 可 | 主要な数字(最大3個、各40字以内) | `["営業利益 △133→△50百万円"]` |
| `reason` | str | 可 | 判定理由(60字以内) | `"赤字幅が6割縮小"` |
| `revision` | object | 可 | 業績修正の数字(§5.4)。業績修正以外は null | `{"metric": "営業利益", "before": -133, "after": -50, "unit": "百万円"}` |
| `model` | str | 可 | 実際に応答したモデル(`response.model`) | `"claude-haiku-5-5"` |
| `input_tokens` | int | 可 | `usage.input_tokens` | `2650` |
| `output_tokens` | int | 可 | `usage.output_tokens` | `410` |
| `notified` | bool | 不可 | Discordに送れたか | `true` |
| `notify_skip_reason` | str | 可 | 送らなかった理由: `"not_positive"`/`"below_strength"`/`"skipped"`/`"dry_run"`/`"backfill"`/`"overflow"`/`"send_failed"` | `null` |
| `judged_at` | str | 不可 | 判定した時刻(ISO 8601 JST) | `"2026-10-15T17:47:31+09:00"` |

#### 4.2.2 本文キャッシュ(ローカルのみ、gitignore)

`cache/ir_texts/<TDnet ID>.txt` に、Claudeに渡した本文テキスト(§5.5で整形した後のもの)をUTF-8で保存する。バックフィル時と、ローカルで `ir_run` を実行したときだけ保存する(Actionsでは保存しない)。PDFが消えた後でも、プロンプトやモデルを変えて再判定できるようにするため。

#### 4.2.3 株価キャッシュ(バックテストのみ、gitignore)

`cache/bars/YYYY-MM-DD.json` に、J-Quants `/equities/bars/daily?date=` の `data` 配列をそのまま保存する。空配列(休場日)も保存してよいが、**実行日当日と未来の日付は保存しない**(当日のデータは夕方まで空のことがあり、空のまま固定されてしまうため)。

### 4.3 データのエッジケース

| ケース | 扱い |
|---|---|
| タイトルが `Q&amp;A` のようにHTMLエンティティのまま返る | `html.unescape` する(既存 `tdnet.py` と同じ) |
| `company_code` が空、または5文字未満(一部のファンド等) | 候補にしない |
| 英字入りコード `"418A0"` | 4桁化すると `"418A"`。J-Quants用の5桁は `"418A0"` |
| `markets_string` に `東` が無い(名証単独 `"名"` 等) | 候補にしない(J-Quantsに株価が無く検証できないため) |
| 会社名が `Ｐ－`(全角)で始まる(TOKYO PRO Market。`markets_string` は `東`) | 候補にしない(`config.exclude_company_prefixes`。一般の個人投資家は売買できない)。バックテストでも集計から外す |
| 決算ピーク日(1日2,000件超) | `limit=3000` で1回で取れる。返ってきた件数がちょうど3000なら警告ログ(`[warn] 3000件で打ち切りの可能性`)を出す |
| 同じIRが前日と当日の一覧の両方に出ることは無いが、ルックバックで複数日を取る | `id` で重複を落とす |
| `update_history` に値がある(差し替え) | 気にしない。`id` が同じなら再判定しない |
| PDFが404(公開から1か月超) | `status="skipped"`, `skip_reason="pdf_not_found"` を記録 |
| PDFが画像だけ(スキャン)でテキストが取れない | 抜き出した本文のひらがな・カタカナ・漢字(U+3040〜U+9FFF)が100文字未満なら `skip_reason="pdf_text_empty"` |
| PDFが壊れていてpypdfが例外 | `skip_reason="pdf_parse_error"` |
| 長いPDF(中期経営計画など数十ページ) | 先頭5ページ・最大8,000字までをClaudeに渡す。切ったことは本文の末尾に `（以下省略：全N ページ中 先頭5ページのみ）` と明記してClaudeに伝える |
| 修正前の予想が「未定」 | Claudeは `revision` を null にする → 強度はClaudeの値を使う |
| 業績修正の数字が赤字(「△133」) | 負の数として扱う(-133) |
| 公表日時が土日祝 | 引け後IR扱い。反応日は次の営業日 |
| J-Quantsの `AdjO`/`AdjC` が null(売買停止・取引不成立) | その日の値は無いものとして、その取引は `price_missing` で集計から外す(件数は出力する) |
| ストップ高で比例配分 | J-Quantsでは 始値=高値=安値=終値=ストップ高値 として1本の足が出るので、そのまま計算する(除外すると強い好材料ほど抜けて成績が下振れする) |

### 4.4 Claude APIの費用見積もり

タイトルのキーワード判定を通る候補件数(2026年の実データで実測、東証上場のみ):

| 日付 | 開示総数 | 候補 |
|---|---|---|
| 2026-10-06(閑散) | 146 | 12 |
| 2026-09-01 | 409 | 15 |
| 2026-10-15(通常) | 521 | 65 |
| 2026-11-06 | 767 | 146 |
| 2026-11-13(決算ピーク) | 2,232 | 358 |

月あたり平均約1,500件、決算月(2・5・8・11月)は約3,000件と見積もる。業績修正のPDFは1〜2ページ(約1,000字/ページ)なので、1件あたり入力約2,700トークン(システムプロンプト込み)、出力約400トークン(思考+JSON)。

| モデル | 1件 | 月平均(1,500件) | 決算月(3,000件) | 初回バックフィル(約2,500件) |
|---|---|---|---|---|
| `claude-opus-5-5`($4/$20 per 1M) | 約$0.019 | 約$28(約4,300円) | 約$57(約8,600円) | 約$48(約7,400円) |
| `claude-sonnet-5-5`($2/$10) | 約$0.0095 | 約$14 | 約$28 | 約$24 |
| **`claude-haiku-5-5`($0.10/$0.50)← 採用** | 約$0.0005 | 約$0.8(約120円) | 約$1.5(約230円) | 約$1.3(約200円) |

(1ドル=155円で換算)**採用は `claude-haiku-5-5`**(ユーザー決定)。分類と数字の抜き出しが中心の作業で、件数が多いので費用を優先した。Haiku 5.5は新しいトークナイザで同じ文章を3割ほど多く数えるが、それでも月300円未満に収まる。Opus/Sonnetの行は、将来 `config/ir.yml` の `model` を変えるときの参考。実行ごとに実際のトークン数を合計し、概算費用をログに出す(§5.6)。

## 5. コアロジック仕様

### 5.1 全体の流れ(`collector/ir_run.py` の `main()`)

```
1. .env を読む(collector.run.load_dotenv を再利用)、config/ir.yml を読む
2. now = 現在時刻(JST)
3. 対象日 = now の日付から lookback_days(既定3)日前までの各日(計4日)
   ※ 「今日」1日だけを見ると、cronが日付をまたいで遅れたときに取りこぼす。
     既存のPTS通知はこれで8月末から全件0件になっている。必ず複数日を見る
4. 各対象日について tdnet.fetch_day(day) で一覧を取る(日と日の間は1秒sleep)
5. ir_filter.select_candidates(一覧, config, now) で候補に絞る(§5.2)
   - published_at が now − max_age_hours(既定80時間)より古いものは捨てる
     (長時間止まった後に古いIRを大量に通知しないため。金曜15時のIRが月曜朝に届く80時間)
6. data/ir_judgments に既にある id を除く(normalize.filter_new_items(候補, IR_DIR))
7. published_at の古い順に並べ、先頭 max_judgments_per_run(既定60)件だけ処理する
   (残りは次の実行で処理される。古い順にするのは、新しいIRに押されて古いIRが永久に後回しにならないため)
8. 各候補について ir_judge.judge(candidate, config) を呼ぶ(§5.3〜5.5)
   - API障害(§10)が起きたらそこで判定を打ち切り、判定済みの分だけ以降の処理に進む
9. 通知対象を選ぶ(§5.6)。--no-notify なら送らない
10. Discordに送る。送れたものに notified=true を付ける
11. 全レコードを normalize.append_items(records, IR_DIR) で追記する
12. 件数・トークン数・概算費用をログに出す
```

### 5.2 候補の絞り込み(`collector/ir_filter.py`)

次の条件を**すべて**満たすIRを候補にする。

1. `company_code` が5文字以上
2. `markets_string` に `"東"` を含む(`config.require_tse: true` のとき)
2-2. 会社名が `exclude_company_prefixes`(既定 `["Ｐ－"]`)のどれでも始まらない
3. タイトルが除外パターン(正規表現)にヒットしない
4. タイトルが包含パターンのどれかにヒットする。**上から順に評価し、最初にヒットしたカテゴリ**を `matched_category` にする

除外パターン(`config/ir.yml` の `exclude_title_regex`):

```
訂正|決算短信|決算説明|補足|結果|取得状況|取得終了|ETF|ＥＴＦ|払込完了|発行内容確定|処分|中止|廃止|撤回|延期|解消|借入|金銭消費貸借|コミットメントライン|当座貸越
```

包含パターン(`config/ir.yml` の `include_title_regex`、順序に意味がある):

| カテゴリ | 正規表現 | ヒット例 |
|---|---|---|
| `earnings_revision` | `業績予想.{0,6}修正\|上方修正\|予想.{0,25}と実績` | 「通期連結業績予想の修正に関するお知らせ」「業績予想（連結・個別）と実績値との差異」 |
| `dividend` | `配当予想.{0,4}修正\|増配\|記念配当\|特別配当\|初配\|復配` | 「配当予想の修正（増配）に関するお知らせ」 |
| `order_contract` | `受注\|契約.{0,2}締結\|採択\|承認\|認可\|特許` | 「大型案件の受注及び、売上計上に関するお知らせ」 |
| `alliance` | `業務提携\|資本提携\|資本業務提携\|業務資本提携` | 「業務資本提携に関するお知らせ」 |
| `buyback` | `自己株式.{0,2}取得\|自己株式.{0,2}買付` | 「自己株式取得に係る事項の決定に関するお知らせ」 |
| `shareholder_benefit` | `株主優待` | 「株主優待制度の導入（新設）に関するお知らせ」 |
| `stock_split` | `株式分割` | 「株式分割及び株式分割に伴う定款の一部変更に関するお知らせ」 |
| `tob` | `公開買付` | 「…公開買付けに関する賛同の意見表明及び応募推奨のお知らせ」 |

除外は「結果」「取得状況」で自社株買いの経過報告を、「前期実績」は包含パターン側(`予想…と実績` は「予想」を含むものだけ)で前期比較の差異開示を落としている。下方修正もこの段階では候補に残る(タイトルで区別できないため)。上下の判定はClaudeと§5.4のルールが行う。

判定例(2026-10-15の実データ):

| タイトル | 結果 |
|---|---|
| 通期業績予想の修正に関するお知らせ | 候補(`earnings_revision`) |
| 個別業績の前期実績値との差異に関するお知らせ | 候補にしない(「予想」が無い) |
| 自己株式の取得結果および取得終了に関するお知らせ | 候補にしない(除外「結果」) |
| 2026年８月期 決算短信〔日本基準〕（連結） | 候補にしない(除外「決算短信」) |
| 財務上の特約が付されたコミットメントライン契約の締結に関するお知らせ | 候補にしない(除外「コミットメントライン」) |
| 配当予想の修正（増配）並びに株主優待制度の変更及び拡充に関するお知らせ | 候補(`dividend`。上から評価して最初にヒット) |

### 5.3 Claudeによる判定(`collector/ir_judge.py` の `call_claude()`)

呼び出しは既存の `~/Claude_Project/nikkei_forecast/forecast/ai_summary.py` の `_call()` と同じ形にする(フォールバックつきで呼び、400ならフォールバック指定を外して1回だけやり直す)。ただし採用モデルの `claude-haiku-5-5` はサーバー側フォールバックに対応していない(`fallbacks` を送ると400)ので、既定の設定では下の `else` 側(フォールバックなし)だけが通る。`if` 側は将来モデルをOpus/Sonnetに変えたときのために残す。

```python
import anthropic

client = anthropic.Anthropic(timeout=config["timeout_sec"])  # ANTHROPIC_API_KEY は環境変数から
common = dict(
    model=config["model"],                      # 既定 "claude-haiku-5-5"
    max_tokens=config["max_tokens"],            # 既定 4000
    system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
    messages=[{"role": "user", "content": build_user_message(candidate, text)}],
    output_config={"effort": config["effort"],  # 既定 "low"
                   "format": {"type": "json_schema", "schema": JUDGE_SCHEMA}},
)
if uses_fallbacks(config["model"]):
    try:
        resp = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"],
                                           fallbacks="default", **common)
    except anthropic.BadRequestError:
        resp = client.messages.create(**common)
else:
    resp = client.messages.create(**common)
```

- `uses_fallbacks(model)` は `model` が `"claude-opus"`、`"claude-sonnet"`、`"claude-fable"` のどれかで始まるとき True。Haikuはサーバー側フォールバック非対応なので False
- `thinking` パラメータは**指定しない**(Haiku 5.5は適応的思考が既定でオン。思考量は `effort` だけで調整する。Opus 5.5に切り替えた場合は `{"type": "disabled"}` を送ると400になるので、モデルを変えても安全なように常に指定しない)。`temperature` も送らない(Haiku 5.5・Opus 5.5とも400になる)
- `resp.stop_reason == "refusal"` → `skip_reason="refusal"`。`"end_turn"` 以外 → `skip_reason="invalid_response"`
- 本文は `next(b.text for b in resp.content if b.type == "text")` を `json.loads` する。失敗したら `skip_reason="invalid_response"`
- 応答の文字列は後処理で切り詰める: `summary` 120字、`reason` 60字、`key_numbers` は先頭3個・各40字。スキーマに `maxLength` や `maxItems` は書かない(構造化出力で使えない制約がある)

`JUDGE_SCHEMA`:

```json
{
  "type": "object",
  "additionalProperties": false,
  "required": ["judgement", "category", "strength", "summary", "key_numbers", "reason", "revision"],
  "properties": {
    "judgement": {"type": "string", "enum": ["positive", "negative", "neutral"]},
    "category": {"type": "string", "enum": ["earnings_revision", "dividend", "order_contract", "alliance",
                                             "buyback", "shareholder_benefit", "stock_split", "tob",
                                             "approval", "other"]},
    "strength": {"type": "integer", "enum": [1, 2, 3]},
    "summary": {"type": "string"},
    "key_numbers": {"type": "array", "items": {"type": "string"}},
    "reason": {"type": "string"},
    "revision": {
      "anyOf": [
        {"type": "null"},
        {"type": "object", "additionalProperties": false,
         "required": ["metric", "before", "after", "unit"],
         "properties": {
           "metric": {"type": "string", "enum": ["営業利益", "経常利益", "税引前利益", "当期純利益"]},
           "before": {"type": "number"},
           "after": {"type": "number"},
           "unit": {"type": "string"}}}
      ]
    }
  }
}
```

`SYSTEM_PROMPT`(このまま使う。日付や件数など毎回変わる値を入れないこと。入れるとプロンプトキャッシュが効かなくなる):

```
あなたは日本株の適時開示を読み、株価への短期的な影響を判定するアナリストです。
渡された適時開示の本文を読み、翌営業日の株価にプラスに働く内容かを判定してJSONで返してください。

判定(judgement):
- positive: 翌営業日の株価にプラスに働く可能性が高い(上方修正、増配、大型受注、自社株買い、TOBへの賛同など)
- negative: マイナスに働く可能性が高い(下方修正、減配、優待廃止、希薄化など)
- neutral: どちらとも言えない、影響が小さい、または本文から判断できない
判断に迷う場合は neutral にしてください。

分類(category): earnings_revision(業績予想の修正、予想と実績の差異) / dividend(配当) /
order_contract(受注・契約) / alliance(業務・資本提携) / buyback(自己株式取得) /
shareholder_benefit(株主優待) / stock_split(株式分割) / tob(公開買付け) /
approval(許認可・承認・採択・特許) / other(その他)

強度(strength)は影響の大きさ(プラスでもマイナスでも)を1〜3で付けてください:
- 配当: 年間配当の増加率20%以上、初配、復配は3 / 増加率5%以上20%未満は2 / それ以外は1
- 受注・契約: 金額が直近の通期売上高の10%以上は3 / 3%以上10%未満は2 / 3%未満または金額不明は1
- 自己株式取得: 取得株数の上限が発行済株式数(自己株式を除く)の3%以上は3 / 1%以上3%未満は2 / 1%未満は1
- 株主優待: 新設は2 / 拡充は1(縮小・廃止は negative)
- 株式分割: 2
- 公開買付け: 対象会社として賛同し、買付価格が直前終値より20%以上高いものは3 / 賛同でプレミアム20%未満は2 /
  買付者側の開示、反対表明は neutral で1
- 業務・資本提携: 相手が大手企業(東証プライム上場または売上高1兆円以上)で資本の移動を伴うものは2 / それ以外は1
- 許認可・承認・採択・特許: 医薬品・医療機器の製造販売承認、または金額が売上高の10%以上の採択は2 / それ以外は1
- 業績修正: 下の revision を正しく埋めてください(強度はプログラム側で計算します)。revision を埋められない場合のみ
  影響の大きさで判断してください
- その他: 影響の大きさで判断してください

revision: category が earnings_revision のときだけ、修正前(または予想)と修正後(または実績)の利益を入れてください。
- 利益の種類は 営業利益 → 経常利益 → 税引前利益 → 当期純利益 の順で、本文にある最初のものを使ってください
- 通期の数字を優先し、通期が無い場合だけ中間期などの数字を使ってください
- 「△」「▲」は負の数です。before と after は同じ単位にし、unit にその単位(例: 百万円)を入れてください
- 修正前が「未定」「-」など数字が無い場合、または業績修正以外の開示では null にしてください

summary: 何が起きたかを数字を入れて120字以内で。
key_numbers: 判断の根拠になる数字を最大3個(例:「営業利益 443→653百万円(+47%)」「受注額 12億円(売上高の18%)」)。
reason: 判定の理由を60字以内で。
本文に書かれていないことを推測で補わないでください。
```

`build_user_message(candidate, text)` が返す文字列(この形式で固定):

```
会社名: Ｇ－ＣａＳｙ(9215)
タイトル: 業績予想の修正に関するお知らせ
公表日時: 2026-10-15 17:00
--- 本文 ---
<§5.5 で整形した本文テキスト>
```

### 5.4 強度の決め方(`ir_judge.apply_rules()`)

Claudeの応答を受け取った後、業績修正だけはプログラムで判定と強度を上書きする。LLMの数字の読み取りは信用するが、閾値の当てはめは毎回同じ結果になるようにコードで行うため。

```
入力: resp(Claudeの応答JSON)
if resp.category == "earnings_revision" and resp.revision is not None:
    b = revision.before, a = revision.after
    if b > 0:
        r = (a - b) / b
        if   r >= 0.30:  judgement, strength = "positive", 3
        elif r >= 0.10:  judgement, strength = "positive", 2
        elif r >  0:     judgement, strength = "positive", 1
        elif r == 0:     judgement, strength = "neutral",  1
        elif r > -0.10:  judgement, strength = "negative", 1
        elif r > -0.30:  judgement, strength = "negative", 2
        else:            judgement, strength = "negative", 3
        ※ a <= 0(黒字→赤字)は r <= -1 なので自動的に negative/3 になる
    elif b == 0:
        if   a > 0: judgement, strength = "positive", 3
        elif a == 0: judgement, strength = "neutral", 1
        else:        judgement, strength = "negative", 2
    else:  # b < 0(赤字予想)
        if a > 0:
            judgement, strength = "positive", 3          # 黒字転換
        else:
            improve = (a - b) / abs(b)                   # 赤字の縮小率。正なら改善
            if   improve >= 0.50: judgement, strength = "positive", 2
            elif improve >  0:    judgement, strength = "positive", 1
            elif improve == 0:    judgement, strength = "neutral",  1
            elif improve > -0.50: judgement, strength = "negative", 1
            else:                 judgement, strength = "negative", 2
    strength_source = "rule"
else:
    judgement, strength = resp.judgement, resp.strength
    strength_source = "llm"
```

閾値(0.30 / 0.10 / 0.50)は `config/ir.yml` の `revision_thresholds` に置き、コードに直書きしない。

実例(実データ):

| 銘柄 | revision | 計算 | 結果 |
|---|---|---|---|
| 9215 CaSy(2026-10-15 17:00) | 営業利益 -133 → -50 百万円 | b<0, a<0, improve = (−50+133)/133 = 0.624 | positive / 2 |
| 418A ウリドキ(2026-11-13 18:00) | 営業利益 443 → 653 百万円 | r = 210/443 = 0.474 | positive / 3(ただし名証単独なので§5.2で候補にならない) |
| 架空 | 経常利益 1,000 → 950 | r = −0.05 | negative / 1 |

### 5.5 PDFテキストの取り出し(`ir_judge.extract_text()`)

1. `requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)`。`USER_AGENT = "disclosure_radar/1.0 (personal research)"`
2. HTTP 404 → `skip_reason="pdf_not_found"`。その他の失敗(タイムアウト、5xx、接続エラー)は**記録しない**(次の実行で再挑戦する)。1回の実行でこの種の失敗が5件に達したら、残りの判定を打ち切る
3. `pypdf.PdfReader(io.BytesIO(res.content))` で開き、先頭 `max_pages`(既定5)ページの `extract_text()` を `"\n"` でつなぐ。`None` は空文字にする
4. 各行の末尾の空白を削り、3行以上続く空行を1行の空行にまとめる
5. `max_chars`(既定8,000)を超えたら8,000字で切る
6. ページ数が5を超えたか、8,000字で切ったときは、末尾に `\n（以下省略：全{総ページ数}ページ中 先頭{読んだページ数}ページ、{max_chars}字まで）` を付ける。Claudeに切ったことを伝えるため
7. U+3040〜U+9FFF の文字が100文字未満なら `skip_reason="pdf_text_empty"`

### 5.6 通知(`notify.send_ir_alerts()`)

通知対象: `status=="judged"` かつ `judgement=="positive"` かつ `strength >= notify_min_strength`(既定2)。

それ以外の `notify_skip_reason`:
- `status=="skipped"` → `"skipped"`
- `judgement != "positive"` → `"not_positive"`
- 強度不足 → `"below_strength"`
- `--no-notify` → `"dry_run"`、バックフィル → `"backfill"`

並べ順: `strength` 降順、同じなら `published_at` 昇順。1回の実行で送るのは先頭 `max_alerts_per_run`(既定50)件まで。超えた分は `notify_skip_reason="overflow"` にし、最後のメッセージの `content` に `ほか{N}件の好材料IRは件数上限のため省略しました` と書く。

送り方: 10件ずつ1メッセージ(`{"embeds": [...]}`)で送り、メッセージの間は1秒sleep。HTTP 429 なら応答JSONの `retry_after`(秒)だけ待って同じメッセージを1回だけ再送する。200/204 以外なら、そのメッセージに入っていたレコードを `notified=false`, `notify_skip_reason="send_failed"` にし、残りのメッセージも送らず、レコードを保存した後に `exit 1` する(失敗をActionsの赤バツで気づけるようにする)。

embedの形(`notify._to_ir_embed(record)`):

```
title:       "{emoji} {label} {星} | [{code}] {company}"   (250字で切る)
url:         record.url
color:       strength 3 → 0x2E7D32(濃い緑)、strength 2 → 0x66BB6A(緑)
description: (改行区切り、2000字で切る)
  1行目: revision があれば "**{metric} {before}→{after}{unit}({変化})**"
         変化は b>0 なら "{r:+.1%}"、b<=0 で a>0 なら "黒字転換"、b<0 で a<0 なら "赤字縮小"
  2行目: summary
  3行目以降: key_numbers を1個1行、先頭に "・"
  最終行: "公表 {MM/DD HH:MM} ・ {title}"
footer:      {"text": "判定: {model} ・ 参考情報(売買推奨ではありません)"}
```

- 星: strength 3 → `★★★`、2 → `★★☆`
- 数字の表示: 整数ならカンマ区切り(`1,000`)、小数があれば小数1桁。負の数は `△133` と表示する
- emojiとlabel(`notify._IR_LABEL`):

| category | emoji | label |
|---|---|---|
| earnings_revision | 📈 | 業績上方修正 |
| dividend | 💴 | 増配・配当 |
| order_contract | 📝 | 受注・契約 |
| alliance | 🤝 | 提携 |
| buyback | 💰 | 自社株買い |
| shareholder_benefit | 🎁 | 株主優待 |
| stock_split | ✂️ | 株式分割 |
| tob | 📣 | TOB |
| approval | ✅ | 承認・採択 |
| other | 🟢 | 好材料 |

表示例:

```
📈 業績上方修正 ★★☆ | [9215] Ｇ－ＣａＳｙ
**営業利益 △133→△50百万円(赤字縮小)**
通期予想を修正。営業損失は1.33億円から0.50億円に縮小する見通し。自治体連携の拡大などで売上高も前回予想を上回る。
・営業利益 △133→△50百万円
・売上高 2,124→2,150百万円(+1.2%)
公表 10/15 17:00 ・ 業績予想の修正に関するお知らせ
判定: claude-haiku-5-5 ・ 参考情報(売買推奨ではありません)
```

実行の最後に1行ログを出す:
`判定 {n}件(好材料{p} / 通知{s} / skipped {k}) 入力{in}tok 出力{out}tok 概算${cost:.2f}`。
概算費用は `config/ir.yml` の `price_per_mtok` からモデルごとに計算する(表に無いモデルは `概算$?`)。

### 5.7 バックフィル(`python -m collector.ir_run --backfill 2026-10-17:2026-11-16`)

- 指定範囲の各日(両端を含む)の一覧を取り、§5.2の絞り込み(`max_age_hours` は無視)と、既判定の除外を行う
- `--yes` が無ければ「候補 N件、モデル M、概算 $X」を表示して何もせず終了する(誤って費用を使わないため)
- `--yes` があれば全件を判定する(`max_judgments_per_run` は無視。`--max` を指定したらその件数で止める)
- 通知はしない(`notified=false`, `notify_skip_reason="backfill"`)
- 本文を `cache/ir_texts/` に保存する
- 判定100件ごとに途中までのレコードを追記保存する(途中で止まっても費用が無駄にならないように)
- **PDFは約1か月で消えるので、バックフィルはフェーズ3が終わったらすぐ実行する**。日が経つほど検証に使える日数が減る

### 5.8 入出力の実例(検算用の固定ケース)

テストでは次を固定ケースとして使う(Claude APIは呼ばず、応答JSONを直接与える)。

**ケースA: 9215 CaSy 業績修正(rule上書き)**
- 入力(Claudeの応答として与える): `{"judgement": "neutral", "category": "earnings_revision", "strength": 1, "summary": "…", "key_numbers": ["営業利益 △133→△50百万円"], "reason": "…", "revision": {"metric": "営業利益", "before": -133, "after": -50, "unit": "百万円"}}`
- 期待: `judgement="positive"`, `strength=2`, `strength_source="rule"`、通知対象になる(Claudeが neutral と言ってもルールが優先される)

**ケースB: 増配(LLMの値を採用)**
- 入力: `{"judgement": "positive", "category": "dividend", "strength": 3, …, "revision": null}`
- 期待: `positive` / `3` / `"llm"`

**ケースC: 候補の絞り込み**
- `{"company_code": "418A0", "markets_string": "名", "title": "業績予想の修正に関するお知らせ"}` → 候補にしない
- `{"company_code": "92150", "markets_string": "東", "title": "業績予想の修正に関するお知らせ"}` → 候補、`matched_category="earnings_revision"`、`code="9215"`

## 6. アーキテクチャとファイル構成

```
disclosure_radar/
├── collector/
│   ├── ir_run.py          (新規) エントリポイント。§5.1 / §5.7
│   ├── ir_filter.py       (新規) 候補の絞り込み。§5.2
│   ├── ir_judge.py        (新規) PDF取得・本文抽出・Claude呼び出し・強度ルール。§5.3〜5.5
│   ├── notify.py          (変更) send_ir_alerts / _to_ir_embed / _IR_LABEL を追加。既存関数は触らない
│   ├── normalize.py       (変更なし) filter_new_items / append_items を items_dir 指定で再利用
│   ├── run.py             (変更なし) load_dotenv を再利用
│   └── sources/
│       └── tdnet.py       (変更) fetch_day() を追加。既存の fetch_after_close は触らない
├── backtest/
│   ├── __init__.py        (新規、空)
│   ├── prices.py          (新規) J-Quants v2 の日足取得とキャッシュ
│   └── ir_backtest.py     (新規) §9 のバックテスト
├── config/
│   └── ir.yml             (新規) 設定。§6.3
├── data/
│   └── ir_judgments/      (新規) .gitkeep を置く。Actionsがcommitする
├── cache/                 (新規、gitignore) ir_texts/ と bars/
├── tests/
│   ├── test_ir_filter.py  (新規)
│   ├── test_ir_judge.py   (新規)
│   ├── test_ir_notify.py  (新規)
│   └── test_ir_backtest.py(新規)
├── .github/workflows/ir.yml (新規)
├── requirements.txt       (変更) anthropic と pypdf を追加
├── .gitignore             (変更) cache/ と backtest/out/ を追加
└── CLAUDE.md              (変更) Pythonバージョンの記述と本機能の起動方法を追記
```

### 6.1 各ファイルの責務と公開関数

**`collector/sources/tdnet.py`(追加分)**

```python
def fetch_day(day, limit=3000):
    """day(date, JST)の適時開示を全件返す。各要素は §4.1 の Tdnet 辞書に
    title / company_name を html.unescape したもの。件数が limit と同じなら警告を print する。"""
```

**`collector/ir_filter.py`**

```python
def load_config(path=CONFIG_PATH) -> dict          # config/ir.yml の "ir" キー
def to_candidate(doc) -> dict                        # Tdnet辞書 → §4.2.1 の前半フィールド(id〜published_at)
def match_category(title, config) -> str or None     # §5.2 の包含/除外判定。除外なら None
def select_candidates(docs, config, now, ignore_age=False) -> list[dict]
    # §5.2 の全条件 + max_age_hours。matched_category を付けて返す。id 重複は落とす
```

**`collector/ir_judge.py`**

```python
SYSTEM_PROMPT = "..."   # §5.3 の文面
JUDGE_SCHEMA = {...}    # §5.3

class SkipJudgement(Exception):      # 記録して先へ進む失敗(reason 属性に skip_reason)
class TransientError(Exception):     # 記録せず次回に回す失敗(PDFの一時エラー)
class ApiUnavailable(Exception):     # この実行での判定を打ち切る失敗(§10)

def direct_pdf_url(document_url) -> str               # "rd.php?" より後ろ。無ければそのまま
def extract_text(pdf_bytes, max_pages, max_chars) -> str   # §5.5 の 3〜7
def fetch_pdf(url) -> bytes                           # §5.5 の 1〜2
def build_user_message(candidate, text) -> str        # §5.3
def call_claude(candidate, text, config) -> (dict, dict)   # (応答JSON, {"model", "input_tokens", "output_tokens"})
def apply_rules(resp, config) -> dict                 # §5.4。{"judgement", "strength", "strength_source"}
def postprocess(resp) -> dict                         # 文字数の切り詰め
def judge(candidate, config, text_cache_dir=None) -> dict
    # fetch_pdf → extract_text →(text_cache_dir があれば保存)→ call_claude → apply_rules
    # → §4.2.1 の完成レコード(notified 等は仮に False/None)。SkipJudgement は status="skipped" のレコードにして返す
```

デバッグ用CLI(フェーズ1で使う): `python -m collector.ir_judge --url <PDF URL> --company <会社名> --code <4桁> --title <タイトル>` で、1件を判定してレコードをJSONで標準出力に出す(ファイルには書かない)。

**`collector/notify.py`(追加分)**

```python
_IR_LABEL = {...}                                   # §5.6 の表
def _format_amount(value) -> str                    # 1000 → "1,000"、-133 → "△133"、12.5 → "12.5"
def _to_ir_embed(record) -> dict                    # §5.6
def send_ir_alerts(records, webhook_url, max_alerts=50) -> list[str]
    # 送れたレコードの id のリストを返す。§5.6 の分割・429・失敗時の扱い。
    # 送信失敗時は送れた分の id を持った IrSendError(sent_ids, message) を raise する
```

**`collector/ir_run.py`**

```python
def main()     # argparse: --no-notify / --max N / --backfill FROM:TO / --yes
```

**`backtest/prices.py`**

```python
def load_dotenv()                       # collector.run.load_dotenv を呼ぶだけ
def bars_on(day) -> dict                # {5桁コード: 行dict}。キャッシュ §4.2.3 を通す。空なら {}
def is_trading_day(day) -> bool         # bars_on(day) が空でない
def next_trading_day(day, n=1) -> date  # day より後の n 番目の営業日。最大20日先まで探して無ければ None
def prev_trading_day_or_same(day) -> date  # day 以前で最も近い営業日
```

J-Quantsへのリクエストは `requests.get(url, headers={"x-api-key": key}, params={"date": "YYYY-MM-DD"}, timeout=30)`。`resp.json().get("data", [])` で取り出す。`pagination_key` があれば付けて繰り返す(1日分なら通常は1回で終わる)。429 なら10秒待って3回まで再試行。

**`backtest/ir_backtest.py`**: §9.6。

### 6.2 ライブラリ

`requirements.txt` に追記:

```
anthropic>=0.125,<1
pypdf>=4.3,<6
pycryptodome>=3.15,<4
```

`pycryptodome` はAES暗号化(閲覧パスワードなし)のPDFを pypdf が読むために必要(実装時に判明。`cryptography` はこのMacでビルドできなかったので使わない)。

- ローカルの `.venv` は `/usr/local/bin/python3.9 -m venv .venv` で作り直し、`.venv/bin/pip install -r requirements.txt -r requirements-dev.txt` する。既存コードは3.7互換で書かれているので3.9でもそのまま動く
- Actionsは既存と同じ Python 3.11
- 新しいコードも型ヒントは `typing` のコメント形式か `List[...]` を使う(`list[str]` の組み込みジェネリクスは3.9では関数注釈で使えない)。`:=` は3.9なら使えるが、既存コードに合わせて使わない
- `anthropic` 1.x は Python 3.10以上が必要なので `<1` に固定する

### 6.3 設定ファイル(`config/ir.yml`)

```yaml
# 好材料IR通知の設定(設計書: docs/設計書_好材料IR通知.md)
ir:
  lookback_days: 3              # 今日に加えて何日前までのTDnet一覧を見るか
  max_age_hours: 80             # これより古い公表のIRは判定しない(通常実行のみ)
  require_tse: true             # 東証上場(markets_string に「東」)だけを対象にする
  max_judgments_per_run: 60     # 1回の実行で判定する最大件数
  max_alerts_per_run: 50        # 1回の実行で通知する最大件数
  notify_min_strength: 2        # 通知する強度の下限
  pdf_max_pages: 5
  pdf_max_chars: 8000
  pdf_interval_sec: 1           # PDF取得の間隔
  model: claude-haiku-5-5
  effort: low
  max_tokens: 4000
  timeout_sec: 120
  price_per_mtok:               # 概算費用のログ用(USD / 100万トークン、入力・出力)
    claude-opus-5-5: [4.0, 20.0]
    claude-sonnet-5-5: [2.0, 10.0]
    claude-haiku-5-5: [0.10, 0.50]
  revision_thresholds:
    strong: 0.30                # これ以上の増益率で強度3
    medium: 0.10                # これ以上で強度2
    loss_shrink: 0.50           # 赤字の縮小率がこれ以上で強度2
  exclude_title_regex: "訂正|決算短信|決算説明|補足|結果|取得状況|取得終了|ETF|ＥＴＦ|払込完了|発行内容確定|処分|中止|廃止|撤回|延期|解消|借入|金銭消費貸借|コミットメントライン|当座貸越"
  include_title_regex:          # 上から順に評価する
    - [earnings_revision, "業績予想.{0,6}修正|上方修正|予想.{0,25}と実績"]
    - [dividend, "配当予想.{0,4}修正|増配|記念配当|特別配当|初配|復配"]
    - [order_contract, "受注|契約.{0,2}締結|採択|承認|認可|特許"]
    - [alliance, "業務提携|資本提携|資本業務提携|業務資本提携"]
    - [buyback, "自己株式.{0,2}取得|自己株式.{0,2}買付"]
    - [shareholder_benefit, "株主優待"]
    - [stock_split, "株式分割"]
    - [tob, "公開買付"]
```

### 6.4 GitHub Actions(`.github/workflows/ir.yml`)

```yaml
name: ir

on:
  schedule:
    # 毎日、毎時17分と47分(00分はGitHub側の混雑で遅れやすいので避ける)
    - cron: "17,47 * * * *"
  workflow_dispatch:
    inputs:
      no_notify:
        description: "通知しない(true/false)"
        default: "false"
      max:
        description: "判定する最大件数(空なら設定値)"
        default: ""

concurrency:
  group: ir
  cancel-in-progress: false

permissions:
  contents: write

jobs:
  ir:
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"
          cache: pip
      - name: 依存インストール
        run: pip install --quiet -r requirements.txt
      - name: 判定・通知
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
          DISCORD_WEBHOOK_URL_IR: ${{ secrets.DISCORD_WEBHOOK_URL_IR }}
        run: |
          ARGS=""
          if [ "${{ github.event.inputs.no_notify }}" = "true" ]; then ARGS="$ARGS --no-notify"; fi
          if [ -n "${{ github.event.inputs.max }}" ]; then ARGS="$ARGS --max ${{ github.event.inputs.max }}"; fi
          python -m collector.ir_run $ARGS
      - name: データをcommit
        if: always()
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "github-actions[bot]@users.noreply.github.com"
          git add data/ir_judgments
          if ! git diff --cached --quiet; then
            git commit -m "IR判定結果 ($(TZ=Asia/Tokyo date '+%Y-%m-%d %H:%M') JST)"
            git pull --rebase origin master
            git push
          else
            echo "新着なし"
          fi
```

`if: always()` にするのは、通知に失敗して `exit 1` した実行でも判定結果(費用をかけたもの)を保存するため。`git add` のパスは `data/ir_judgments` に限定する(EDINET収集やPTSのデータを巻き込まないため)。

### 6.5 環境変数

| 変数 | 用途 | 置き場所 |
|---|---|---|
| `ANTHROPIC_API_KEY` | Claude API | `.env` とリポジトリsecret |
| `DISCORD_WEBHOOK_URL_IR` | 通知先(新チャンネル) | `.env` とリポジトリsecret |
| `JQUANTS_API_KEY` | バックテストのみ | `.env` のみ(`~/Claude_Project/trade_dashboard/.env` と同じ値) |

`DISCORD_WEBHOOK_URL_IR` が未設定のときは、`--no-notify` でなければ**判定を始める前に** `exit 1` する(費用をかけた後に送れないと分かるのを防ぐ)。既存の `DISCORD_WEBHOOK_URL` に代わりに送ることはしない。

## 9. バックテスト設計

### 9.1 検証する仮説

「本機能が通知対象と判定する引け後IR(好材料・強度2以上)は、反応日(公表後最初の営業日)の始値が基準日(公表前最後の営業日)の終値を上回る。具体的には、ギャップの平均が+1.0%以上、ギャップが正の割合が55%以上になる」。

- エントリー: 実際の売買ではなく情報の検証。ギャップは寄り前にPTSや気配で見える値動きで、寄り付きの成行買いでは取れない。そのため売買コストは引かない
- 比較対象: TOPIX連動ETF(1306)の同じ区間のギャップ。超過ギャップも出す
- 参考として、寄り付きで買った場合の当日の値動き(始値→終値)と5営業日の値動きも出す

### 9.2 データ期間と対象範囲

- 判定データ: `data/ir_judgments/*.jsonl` のうち `status=="judged"` の全件。内訳は、バックフィル(2026-10-17〜2026-11-16の約30日)と、本番運用で貯まる分
- 最終判定は、データの期間が**3か月**(2026-10-17〜2027-01-16)そろってから行う。それより前の実行結果には「暫定」と表示する
- 対象: 東証上場銘柄のみ(§5.2で絞り込み済み)
- この期間は決算ピーク(11月中旬)を含むので、通常期と決算期の両方が入る。1つの相場環境しか含まないので、合格しても半年後に再検証する
- インサンプル/アウトオブサンプルの分割はしない。理由: 閾値(強度2以上)を先に固定してから検証するので、パラメータ探索をしていない。強度の閾値を変えたくなったら、変えた後の期間(新しいデータ)で再検証する

### 9.3 シミュレーション規則

各判定レコードについて、公表日時 `p`(JST)から次を決める。

```
D = p の日付
if is_trading_day(D) and 09:00 <= p.time() < 15:30:
    timing = "intraday"
    base = D の前の営業日 = prev_trading_day_or_same(D - 1日)
    R    = D                                   # 参考集計のみ
elif is_trading_day(D) and p.time() < 09:00:
    timing = "after_close"
    base = prev_trading_day_or_same(D - 1日)
    R    = D
else:  # 営業日の15:30以降、または非営業日
    timing = "after_close"
    base = prev_trading_day_or_same(D)
    R    = next_trading_day(D)

R5 = next_trading_day(R, 4)                    # R を1日目として5営業日目

gap      = AdjO(R) / AdjC(base) − 1
oc       = AdjC(R) / AdjO(R)   − 1
hold5    = AdjC(R5) / AdjO(R)  − 1
各値の excess_* = 銘柄の値 − 1306(コード "13060")の同じ区間の値
```

- 値の計算に使う足(base, R, R5)のどれかで `AdjO`/`AdjC` が null、または銘柄の行が無い → その値は null。gap が null の取引は `price_missing` として集計から外し、件数を表示する
- R5 がまだ来ていない(データ期間の末尾)→ hold5 は null(gap と oc は計算する)
- 1306 の値が null → excess は null(その取引の excess だけ集計から外す)
- **同じ銘柄・同じ反応日Rの重複**: 業績修正と増配が同時に出るなど、`(code, R)` が同じレコードが複数あるときは1取引にまとめる。まとめた取引のグループは、含まれるレコードのうち最も上位のもの(通知対象 > 好材料・強度1 > 対照群)、カテゴリと強度は強度が最大のレコードのものを使う

### 9.4 バイアス対策

- **ルックアヘッド**: 判定に使うのはIR本文だけで、公表時点で入手できる。株価は判定に使わない。基準日の終値は公表前に確定している値だけを使う(引け後IRの基準日はその日の終値。ざら場IRは前日終値で、当日の動きが混ざるので主集計から外す)
- **モデルの事前知識**: バックフィルは公表から最大1か月後に判定するが、検証に使うIRは2026-10-17以降に公表されたものだけで、モデルの学習データにその後の値動きは含まれない。**2026年6月以前のIRでバックテストしてはいけない**(学習データに結果が入っているかもしれない)
- **生存者バイアス**: 日付ごとに全銘柄の日足を取るので、後で上場廃止になった銘柄も含まれる。問題なし
- **過剰最適化**: 強度の閾値(2以上)と業績修正の閾値(30%/10%/50%)は検証前に固定してある。結果を見て変えた場合は、変えたことと変えた後の期間を出力に記録し、変えた後の新しいデータで再検証する。強度別・カテゴリ別の全結果を必ず出す(良いところだけ見ない)

### 9.5 評価指標と合格基準

集計グループ(判定は**現在の** `config/ir.yml` の `notify_min_strength` で付け直す。レコードの `notified` は使わない。バックフィル分は通知していないため):

| グループ | 条件 |
|---|---|
| 通知対象 | judgement=positive かつ strength ≥ notify_min_strength |
| 好材料・弱 | judgement=positive かつ strength < notify_min_strength |
| 対照群 | judgement が neutral か negative(キーワードで候補にはなったが好材料と判定されなかったもの) |

各グループ × timing(after_close / intraday)で出す指標:

| 指標 | 定義 |
|---|---|
| 取引数 N | 集計に入った取引数。30未満なら「(N<30: 統計的に弱い)」と併記 |
| 平均ギャップ | gap の算術平均(%表示、小数2桁) |
| 中央値ギャップ | gap の中央値 |
| ギャップ勝率 | gap > 0 の割合(gap == 0 は勝ちに数えない) |
| 平均超過ギャップ | excess_gap の平均 |
| 平均 oc / 平均 hold5 | 参考 |
| price_missing 件数 | 外した件数 |

**合格基準**(通知対象 × after_close で判定):
- 取引数 N ≥ 100
- 平均ギャップ ≥ +1.00%
- ギャップ勝率 ≥ 55.0%

3つとも満たせば「合格」、Nだけ不足なら「データ不足」、それ以外は「不合格」。合格基準はユーザーと合意済みの値なので変えない。参考として、「通知対象の平均ギャップ − 対照群の平均ギャップ」も出す(Claudeで判定する意味があるかを見るため。合否には使わない)。

不合格だった場合の扱い: 通知は止めず、強度別・カテゴリ別の表を見てユーザーと閾値の見直しを相談する(このスクリプトは閾値を自動で変えない)。

### 9.6 実装仕様

- ファイル: `backtest/ir_backtest.py`
- 実行: `.venv/bin/python -m backtest.ir_backtest --from 2026-10-17 --to 2027-01-16`(`--from`/`--to` は `published_at` の日付で絞る。省略時は全期間)
- 出力1(標準出力):
  - 期間、判定件数、モデル別件数、「暫定」かどうか(期間が3か月未満なら暫定)
  - グループ × timing の表(§9.5の指標)
  - 通知対象 × after_close の強度別の表、カテゴリ別の表
  - 合格判定の1行: `判定: 合格 / 不合格 / データ不足(N=…, 平均ギャップ=…, 勝率=…)`
- 出力2(CSV): `backtest/out/ir_trades_<実行日YYYYMMDD>.csv`、1行1取引(§9.3でまとめた後)。列:
  `group, timing, code, company, category, strength, strength_source, published_at, base_date, reaction_date, base_close, reaction_open, reaction_close, r5_date, r5_close, gap, oc, hold5, excess_gap, excess_oc, excess_hold5, ids, titles`
  (`ids`/`titles` はまとめた全レコードを ` | ` で連結。比率は小数のまま、例 0.2014)
- 検算用の固定ケース(実データ。`tests/test_ir_backtest.py` で、株価をモックして確認する):

| ケース | 公表 | 基準日 終値 | 反応日 始値/終値 | 5営業日目 終値 | 1306 基準日終値 / 反応日始値 | 期待値 |
|---|---|---|---|---|---|---|
| 5018 業績予想・配当予想の修正(増配) | 2026-10-15(木) 16:00 → after_close | 10/15: 2483 | 10/16: 2983 / 2983 | 10/22: 2911 | 421.0 / 425.6 | gap = +20.14%、excess_gap = +19.04pt、oc = 0.00%、hold5 = −2.41% |
| 9215 CaSy 業績予想の修正 | 2026-10-15(木) 17:00 → after_close | 10/15: 1000 | 10/16: 1000 / 969 | 10/22: 980 | 421.0 / 425.6 | gap = 0.00%(勝ちに数えない)、excess_gap = −1.09pt、oc = −3.10%、hold5 = −2.00% |
| 金曜夜のIR | 2026-11-13(金) 18:00 | 基準日 = 11/13 | 反応日 = 11/16(月) | — | — | 日付の決定だけを確認 |
| ざら場IR | 2026-10-15(木) 13:00 | — | — | — | — | timing = intraday |

  10/16〜10/22の営業日は 10/16, 10/19, 10/20, 10/21, 10/22(R5 = 10/22)。

## 10. エラーハンドリングと異常系

| 状況 | 挙動 | ログ |
|---|---|---|
| TDnet一覧の取得失敗(1日分) | その日をスキップして他の日を続ける。全日失敗なら `exit 1` | `[warn] TDnet一覧取得失敗 YYYY-MM-DD: <例外>` |
| PDF 404 | `skip_reason="pdf_not_found"` で記録 | なし(件数だけ最後に出す) |
| PDFの一時エラー(タイムアウト・5xx・接続) | 記録しない(次回再挑戦)。5件で判定打ち切り | `[warn] PDF取得失敗 <id>: <例外>` |
| テキストが取れない / パース失敗 | `pdf_text_empty` / `pdf_parse_error` で記録 | なし |
| Claude `AuthenticationError` / `PermissionDeniedError` / `NotFoundError`(モデル名誤り) | 判定を打ち切って、判定済みの分を保存して `exit 1` | `[error] Claude API 設定エラー: <型名>` |
| Claude `RateLimitError` / 5xx の `APIStatusError` / `APIConnectionError`(SDKの再試行後も失敗) | 判定を打ち切り、判定済みの分は通知・保存する。1件も判定できていなければ `exit 1` | `[warn] Claude API 一時障害で打ち切り: <型名>` |
| Claude `BadRequestError`(フォールバックなしの再試行でも400) | `skip_reason="api_bad_request"` で記録して次へ | `[warn] 400 <id>: <message先頭200字>` |
| `stop_reason == "refusal"` | `skip_reason="refusal"` | なし |
| JSONが壊れている / 必須キー欠落 / enum外の値 | `skip_reason="invalid_response"` | `[warn] 応答不正 <id>` |
| Discord送信失敗 | §5.6。保存してから `exit 1` | `[error] Discord送信失敗 HTTP <code>` |
| `ANTHROPIC_API_KEY` 未設定 | 判定を始める前に `exit 1` | `[error] ANTHROPIC_API_KEY 未設定` |
| `DISCORD_WEBHOOK_URL_IR` 未設定(通知ありの実行) | 判定を始める前に `exit 1` | `[error] DISCORD_WEBHOOK_URL_IR 未設定` |
| 候補0件 | 正常終了(exit 0) | `新しい候補 0件` |

ログは既存に合わせて `print()` で標準出力に出す(`logging` は使わない)。APIキー・Webhook URLは絶対にログに出さない。

`skip_reason` の値は `pdf_not_found` / `pdf_text_empty` / `pdf_parse_error` / `refusal` / `invalid_response` / `api_bad_request` の6つだけ。

## 11. 実装フェーズ計画

始める前に: `cd ~/Claude_Project/disclosure_radar && git pull`(Actionsがmasterにcommitしているため)。featureブランチ `feature/ir-good-news-notify` を切る(jp-pr-workflowスキル)。

### フェーズ1: 疎通(いちばん不確実な部分を最初に潰す)

作るもの: `.venv` の作り直し、`requirements.txt`、`tdnet.fetch_day`、`ir_judge.py`(`extract_text` / `fetch_pdf` / `call_claude` / `apply_rules` / `judge` とCLI)。

```bash
cd ~/Claude_Project/disclosure_radar
mv .venv .venv37_old && /usr/local/bin/python3.9 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest -q          # 既存テストが3.9でも通ること
.venv/bin/python -c "import datetime as d; from collector.sources import tdnet; print(len(tdnet.fetch_day(d.date(2026,11,13))))"
```
期待: 既存テスト全部成功。件数 `2232`(1000で切れていないこと)。

```bash
.venv/bin/python -m collector.ir_judge --url https://www.release.tdnet.info/inbs/140120261008548131.pdf \
  --company "Ｇ－ＣａＳｙ" --code 9215 --title "業績予想の修正に関するお知らせ"
```
期待: `"status": "judged"`, `"revision": {"metric": "営業利益", "before": -133, "after": -50, …}`, `"judgement": "positive"`, `"strength": 2`, `"strength_source": "rule"`。(このPDFは2026-10-15公表で、公開から約1か月で消える。`"skip_reason": "pdf_not_found"` になったら、直近の一覧から「業績予想の修正」を1件選んで、`judgement` と `revision` が本文の数字と合っていることを目で確認する)

完了条件: 上の2つが期待どおり。`.venv37_old` はユーザーの確認後に削除する(勝手に消さない)。

### フェーズ2: 候補の絞り込みと判定の保存(通知なし)

作るもの: `ir_filter.py`、`ir_run.py`(`--no-notify` / `--max`)、`config/ir.yml`、`data/ir_judgments/.gitkeep`、`tests/test_ir_filter.py`、`tests/test_ir_judge.py`。

```bash
.venv/bin/python -m pytest -q tests/test_ir_filter.py tests/test_ir_judge.py
.venv/bin/python -m collector.ir_run --no-notify --max 5
tail -n 5 data/ir_judgments/$(date +%Y-%m).jsonl
.venv/bin/python -m collector.ir_run --no-notify --max 5     # 2回目
```
期待: 1回目は `判定 5件(…)` と概算費用のログ、jsonlに5行。2回目は**別の**5件を判定する(同じidを2回判定しない)。

### フェーズ3: Discord通知

作るもの: `notify.send_ir_alerts` ほか、`tests/test_ir_notify.py`。

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m collector.ir_run --max 10
```
期待: IR専用チャンネルに通知対象だけが届く(0件のこともある。0件なら `--max 30` で再実行)。jsonlの該当行が `"notified": true`。

完了したら**すぐにバックフィルを実行する**(PDFが消えていくため。費用がかかるので、実行前に表示された概算をユーザーに見せて了承を得る):

```bash
.venv/bin/python -m collector.ir_run --backfill 2026-10-17:2026-11-16          # 件数と概算の表示だけ
.venv/bin/python -m collector.ir_run --backfill 2026-10-17:2026-11-16 --yes    # ユーザーの了承後
```

### フェーズ4: GitHub Actions

作るもの: `.github/workflows/ir.yml`、`.gitignore`、`CLAUDE.md` の追記。PRを作ってマージした後(マージはユーザー)、リポジトリsecretに `ANTHROPIC_API_KEY` と `DISCORD_WEBHOOK_URL_IR` があることを確認する。

```bash
gh secret list --repo nanakahorii7/disclosure_radar
gh workflow run ir.yml --repo nanakahorii7/disclosure_radar -f no_notify=true -f max=3
gh run list --workflow ir.yml --repo nanakahorii7/disclosure_radar -L 1
gh run view <run-id> --repo nanakahorii7/disclosure_radar --log | grep -E "判定|候補|warn|error"
```
期待: 成功。ログに `判定 3件` と、`data/ir_judgments` へのcommit。GitHubのランナーからTDnetのPDFが取れること(取れなければ `pdf_not_found` 以外の失敗がログに出る)を確認する。

### フェーズ5: バックテスト

作るもの: `backtest/prices.py`、`backtest/ir_backtest.py`、`tests/test_ir_backtest.py`。`.env` に `JQUANTS_API_KEY` を追加(`~/Claude_Project/trade_dashboard/.env` から同じ行をコピー)。

```bash
.venv/bin/python -m pytest -q tests/test_ir_backtest.py
.venv/bin/python -m backtest.ir_backtest --from 2026-10-17 --to 2026-11-16
```
期待: 固定ケース(§9.6)のテストが通る。バックフィル分の表と `判定: … (暫定)` が出る。CSVが `backtest/out/` にできる。最終判定は2027-01-16以降に `--to 2027-01-16` で行う。

## 12. 受け入れ基準

- [ ] `pytest -q` が全部通る(既存テスト含む)
- [ ] §5.8 と §9.6 の固定ケースがテストになっていて通る
- [ ] 同じIRを2回判定しない・2回通知しない(フェーズ2の2回目の実行で確認)
- [ ] cronが日付をまたいで遅れても、直近3日分の未判定IRを拾う(`lookback_days` で前日分の候補が出ることをテストで確認)
- [ ] 東証上場でない銘柄、決算短信、自社株買いの「取得結果」は判定しない
- [ ] `DISCORD_WEBHOOK_URL_IR` / `ANTHROPIC_API_KEY` が無いとき、Claudeを呼ぶ前に止まる
- [ ] バックフィルは `--yes` が無いと費用のかかる処理をしない
- [ ] 実行ログに概算費用が出る
- [ ] 既存の `collect` / `pts` ワークフローと、`send_discord` / `send_pts_alerts` / `fetch_after_close` の挙動が変わっていない
- [ ] `.env`、APIキー、Webhook URL、PDF本文(`cache/`)がコミットされていない
- [ ] Actionsの手動実行(`no_notify=true`)が成功し、`data/ir_judgments` がcommitされる

## 13. 落とし穴・やってはいけないこと

- **「今日」の一覧だけを見ない**。Actionsのcronは数時間遅れ、日付をまたぐ。既存のPTS通知(`pts_run.py`)はこれが原因で2026-08-31以降ずっと「引け後IR 0件」になっている。必ず `lookback_days` 分を見て、処理済みかどうかは `id` で判断する
- **`tdnet.fetch_after_close` を流用・修正しない**。`limit=1000` で決算ピーク日に切れる。新しい `fetch_day(limit=3000)` を使う。既存関数の修正は別タスク
- **Claude APIに `thinking`、`budget_tokens`、`temperature` を送らない**(`budget_tokens` と `temperature` はHaiku 5.5で400。`thinking: {"type": "disabled"}` はOpus 5.5に切り替えたとき400)。`output_config` の `effort` だけで調整する
- **アシスタントのプリフィル(最後のメッセージをassistantにして続きを書かせる)を使わない**(400)。JSONは `output_config.format` の構造化出力で受け取る
- **モデル名に日付を付けない**(`claude-haiku-5-5` が正。`claude-haiku-5-5-2026xxxx` や `claude-haiku-4-5` の日付付きIDに書き換えない)
- **Haikuに `fallbacks` を送らない**(400。`uses_fallbacks()` でHaikuを除外する)
- **システムプロンプトに日時や件数を入れない**(プロンプトキャッシュが効かなくなる)。IRごとに変わる情報はuserメッセージに入れる
- **業績修正の強度をClaudeに決めさせない**。数字だけ読ませて、§5.4のルールでコードが決める
- **J-QuantsはバックテストだけでActionsでは使わない**。v2の `x-api-key` 認証(v1のトークン取得フローを書かない)。コードは5桁(`"5018"`→`"50180"`)。調整済みの `AdjO`/`AdjC` を使う
- **ストップ高の取引を除外しない**(強い好材料ほど抜けて成績が下振れする)
- **学習データ期間内(2026年6月以前)のIRをバックテストに混ぜない**
- **PDF本文をgitに入れない**(publicリポジトリ)。`cache/` は `.gitignore` に入れる
- **送信成功前にレコードを `notified=true` にしない**。送れた分だけ `true`
- **既存の通知チャンネル(`DISCORD_WEBHOOK_URL` / `DISCORD_WEBHOOK_URL_PTS`)に送らない**
- **`anthropic` 1.x を入れない**(Python 3.10以上が必要。`<1` に固定)
- **`brew install` を使わない**(このMacのHomebrewは壊れ気味)
- **既存の `.venv` を消さない**。`.venv37_old` に退避し、削除はユーザーに確認する
- ワークフローの `git add` を `data/` 全体にしない(他のパイプラインのデータを巻き込む)
