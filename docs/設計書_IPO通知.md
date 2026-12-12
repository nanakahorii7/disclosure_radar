# IPO上場予定通知 設計書

- 作成日: 2026-12-12(同日確定)
- 対象読者: この設計書を読んで実装するAIエージェント
- 前提: 実装者はこの設計書と、ここで参照するファイル以外の文脈を持たない
- 対象リポジトリ: `~/Claude_Project/disclosure_radar`(**`origin/master` を基準にする**。ローカルの作業ツリーが
  古いブランチを指していることがあるので、着手前に `git fetch && git checkout master && git pull` する)

## 1. 目的と背景

ユーザーは日本株のデイトレーダーで、**IPO銘柄のセカンダリー(上場後の売買)**を狙う。公募の抽選には参加しない。
セカンダリーでは「いつ・どの銘柄が上場するか」「その銘柄が軽いか重いか(吸収金額・時価総額)」「売出が多く
上値が重くなりそうか」を事前に把握しておくことが準備のすべてになる。現状はこれを手で調べており、上場日を
見落とすことがある。

このツールは、上場予定の銘柄を**上場日の前営業日の夕方**に詳細つきで、**上場日の朝**に一覧で、Discordの
**IPO専用チャンネル**へ通知する。通知は「その日に注目すべき新規上場銘柄を思い出させる」ためのものであり、
売買サインではない。

将来「どんなIPOが初値後に上がりやすいか」を検証できるよう、上場予定情報を蓄積し、初値と上場後の騰落を
ローカルで計算できるようにしておく。今回は検証そのもの(合格基準つきのバックテスト)は行わない。

設計判断に迷ったときの原則:

- **時刻どおりに届くこと**を最優先する。遅れて届く前日通知は価値がない(§4.4)
- **迷ったら通知する側に倒す**。上場予定は年100社前後と少なく、通知過多の心配がないため。
  取りこぼし(上場日を見落とすこと)のほうが損失が大きい。ただしテクニカル上場は除く
- 既存の3パイプライン(EDINET収集 `collect`、PTS突合 `pts`、好材料IR `ir`)には手を入れない。
  共通部品の `collector/notify.py` の既存関数も変更しない(読み取り専用で再利用はしてよい)

## 2. 用語定義

| 用語 | 本文書での定義 |
|---|---|
| IPO | 東証(プライム・スタンダード・グロース)への新規上場。JPX「新規上場会社情報」ページに載る銘柄のうち、テクニカル上場を除いたもの |
| テクニカル上場 | 持株会社化・合併等に伴う形式的な新規上場。JPXページで会社名の末尾に「*」(半角アスタリスク)が付く。**通知も保存もしない** |
| 直接上場 | 公募・売出を行わない上場。JPXページの「公募・売出価格」欄が `200（注9）` のように「（注9）」付きで、仮条件・公募が `-`。注9の価格は**流通参考値段**であり公開価格ではない |
| 上場日 (D) | 東証で売買が始まる日。JPXページ「上場日」欄の日付 |
| 前営業日 | D より前で最も近い営業日(§5.1) |
| 仮条件 | ブックビルディング前に示される価格帯。例 `1,180～1,250` → 下限1,180円・上限1,250円 |
| 公開価格 | 公募・売出の価格。JPXページ「公募・売出価格（円）」欄 |
| 上限決定 | 公開価格 == 仮条件上限。需要が強かったことを示す |
| 公募株数 | 新たに発行する株数。JPXページは**千株**単位(`300` → 300,000株)。`-` は0株 |
| 売出株数 | 既存株主が売る株数(OAを除く)。JPXページは千株単位 |
| OA | オーバーアロットメントによる売出。JPXページでは売出欄の括弧内に外書き(`1,507.9(OA271.1)` → 売出1,507,900株・OA 271,100株) |
| 吸収金額 | 公開価格 × (公募株数 + 売出株数 + OA株数)。単位は円、表示は億円 |
| 上場時発行済株式総数 | JPXの「会社概要」PDFに記載。公募分を含む |
| 想定時価総額 | 公開価格 × 上場時発行済株式総数。上場時発行済株式総数が取れなければ null(表示は `-`) |
| 売出比率 | (売出株数 + OA株数) ÷ (公募株数 + 売出株数 + OA株数)。分母0(直接上場)なら null。高いほど既存株主の換金色が強い |
| 規模区分 | 吸収金額で決める: 10億円未満=`軽量`、10億円以上50億円未満=`中型`、50億円以上=`大型`、吸収金額 null=区分なし。軽量ほど初値後の値動きが荒くなりやすいという一般的な見方に合わせた目安で、`config/ipo.yml` で変更できる |
| 初値 | 上場後に最初に成立した価格(J-Quants日足で最初に `O` が null でない日の `O`) |
| 初値持ち越し | 上場日に売買が成立せず、初値が翌営業日以降になること |
| 前日通知 (preview) | D の前営業日の夕方に送る詳細通知 |
| 当日朝通知 (morning) | D の朝に送る一覧通知 |
| JST | 日本標準時(UTC+9)。本パイプラインの時刻はすべてJSTで扱う |

## 3. スコープ

やること:

- JPX「新規上場会社情報」ページを取得・解析し、上場予定銘柄を `data/ipo/listings.jsonl` に蓄積する(毎回の実行で更新)
- 各銘柄の「会社概要」PDFから 上場時発行済株式総数・業種・事業の内容・主幹事 を抽出する(銘柄ごとに1回)
- 前日通知と当日朝通知を Discord の IPO専用チャンネル(`DISCORD_WEBHOOK_URL_IPO`)へ送る。上場日ごと・種類ごとに1回だけ
- GitHub Actions ワークフロー `ipo.yml` と、外部cron(cron-job.org)からの起動手順
- 初値・上場後騰落をJ-Quantsから計算してCSVに出すローカル専用スクリプト `backtest/ipo_outcomes.py`

やらないこと(気を利かせて作らないこと):

- 上場承認・仮条件決定・公開価格決定のタイミングでの通知
- 初値決定の通知、ざら場中の監視、初値持ち越しの追跡(初値の有無を当日中に知るには株価APIが要るが、このリポジトリは J-Quants キーを Actions に置かない方針のため)
- 有価証券届出書・Iの部の解析(VC保有比率、ロックアップ等)。解析が重く、JPXページと会社概要PDFで「軽いか重いか」「売り需給が強いか」の判断材料は足りるため
- TOKYO PRO Market の銘柄(一般の個人投資家は売買できず、JPXの掲載ページも別)
- 初値予想、売買判断、スコアリング
- 合格基準つきのバックテスト(§7は蓄積仕様のみ)
- 閲覧UI。※ 本機能はHTTPサーバ・画面を持たないため API設計・UI設計の章は無い
- 既存パイプラインや `DISCORD_WEBHOOK_URL`(大量保有の通知先)への送信。**IPO通知の送り先は `DISCORD_WEBHOOK_URL_IPO` だけ**
- Actions secret への `JQUANTS_API_KEY` の登録

## 4. データ設計

### 4.1 データソース一覧

| ソース | 取得方法 | 認証 | 更新 | 制約・注意 |
|---|---|---|---|---|
| JPX 新規上場会社情報 | `GET https://www.jpx.co.jp/listing/stocks/new/index.html`(HTML、UTF-8) | 不要 | 上場承認・価格決定のたびに更新 | `robots.txt` は全許可。User-Agentを付ける(`collector/sources/pts.py` の `USER_AGENT` を import して使う)。1回の実行で1リクエスト。約10か月分(2026-12-12時点で2026-02-13上場分から)の行が載っている |
| JPX 会社概要PDF | JPXページの各行「会社概要」列のリンク(例 `/listing/stocks/new/t13vrt000002pyr9-att/12UNITECFOODS-Outline.pdf`。`https://www.jpx.co.jp` を前置する) | 不要 | 上場承認時点の情報で固定 | 2ページ程度。`pypdf`(requirements.txt にある)でテキスト抽出できることを確認済み。取得間隔は1秒以上空ける |
| J-Quants v2 日足 | `GET https://api.jquants.com/v2/equities/bars/daily?code=711A0&from=YYYY-MM-DD&to=YYYY-MM-DD` | `x-api-key: $JQUANTS_API_KEY` | 日次 | **`backtest/ipo_outcomes.py`(ローカル)でのみ使う。Actionsでは使わない**。銘柄コードはJPXの4文字コード+`"0"`(`711A` → `711A0`)。レスポンスは `data` キー。上場前の日付には行が無い |
| Discord Webhook | `POST $DISCORD_WEBHOOK_URL_IPO` | URL自体が秘密 | - | 1メッセージにembed最大10個、content最大2000文字。429は `retry_after` 秒待って1回再送(`collector.notify._post_with_retry` を使う) |
| cron-job.org | 外部サービスが GitHub API `POST /repos/nanakahorii7/disclosure_radar/actions/workflows/ipo.yml/dispatches` を定時に叩く | fine-grained PAT(このリポジトリのみ・Actions: Read and write) | - | 設定はユーザーが行う(§6.4)。PATはcron-job.org側にだけ置き、リポジトリには書かない |

### 4.2 JPXページのHTML構造(実測 2026-12-12)

テーブルはページに1つ(`<table class="widetable ...">`)。`<tbody>` の中で**1銘柄が2行(`<tr>`)**に分かれている
(先頭行の上場日セルと会社名セルが `rowspan="2"`)。`<tbody>` の `<tr>` を2つずつ組にして読む。

1行目のセル(`<td>`、左から):

| idx | 内容 | 実例 |
|---|---|---|
| 0 | 上場日 `<br />` (上場承認日) | `2026/12/22<br /> （2026/11/18）` |
| 1 | 会社名(`<a>` で会社サイトへのリンク。「代表者インタビュー」の別リンクが続くことがある。テクニカル上場は末尾に ` *`) | `ユニテックフーズ（株）` / `（株）ASNOVA Companies *` |
| 2 | コード(4文字。英字を含む) | `711A` |
| 3 | 会社概要PDFリンク | `<a href="/listing/.../12UNITECFOODS-Outline.pdf">` |
| 4 | 確認書PDF(使わない) | |
| 5 | 仮条件(円) | `1,180～1,250`(区切りは全角 `～`)/ `-` |
| 6 | 公募(千株) | `300` / `5,080.8` / `-` |
| 7 | 売買単位 | `100` |

2行目のセル:

| idx | 内容 | 実例 |
|---|---|---|
| 0 | 市場区分 | `スタンダード` / `グロース` / `プライム` |
| 1 | Iの部(使わない) | |
| 2 | CG報告書(使わない) | |
| 3 | 公募・売出価格(円) | `1,250` / `-` / `200（注9）`(直接上場の流通参考値段) |
| 4 | 売出(千株)とOA | `1,507.9(OA271.1)` / `(OA246)`(売出0・OAのみ) / `-` |
| 5 | 決算短信(使わない) | |

ページ注記によれば「上場日」欄には**特定の日付ではなく1週間程度の幅をもった期間**が書かれることがある。
その書式は未観測なので、`^\d{4}/\d{2}/\d{2}$` に一致しない上場日はすべて「上場日未確定」として扱う(§4.5)。

### 4.3 スキーマ定義

#### `data/ipo/listings.jsonl`(git管理、Actionsがcommit)

1行1銘柄。キーは `code`。ファイル全体を `listing_date` 昇順(null は末尾)→ `code` 昇順で並べて毎回書き直す
(差分を見やすくするため)。`ensure_ascii=False`、キーの順序は下表の順。

| フィールド | 型 | null | 意味 | 実例 |
|---|---|---|---|---|
| `code` | str | 不可 | JPXの4文字コード | `"711A"` |
| `company` | str | 不可 | 会社名(1つ目の `<a>` のテキスト。リンクが無ければセルのテキスト。前後空白除去) | `"ユニテックフーズ（株）"` |
| `market` | str | 不可 | 市場区分 | `"スタンダード"` |
| `listing_date` | str (YYYY-MM-DD) | 可 | 上場日。期間表記など未確定なら null | `"2026-12-22"` |
| `listing_date_raw` | str | 不可 | 上場日セルの1行目の生テキスト | `"2026/12/22"` |
| `approval_date` | str (YYYY-MM-DD) | 可 | 上場承認日(括弧内)。読めなければ null | `"2026-11-18"` |
| `direct_listing` | bool | 不可 | 公開価格セルに `（注9）` を含むか | `false` |
| `price_range_low` | int | 可 | 仮条件下限(円)。`-` なら null | `1180` |
| `price_range_high` | int | 可 | 仮条件上限(円) | `1250` |
| `offer_price` | int | 可 | 公開価格(円)。`-`・直接上場なら null | `1250` |
| `reference_price` | int | 可 | 直接上場の流通参考値段(円)。直接上場でなければ null | `null` |
| `public_shares` | int | 不可 | 公募株数(株)。`-` は0 | `300000` |
| `secondary_shares` | int | 不可 | 売出株数(OA除く、株)。空・`-` は0 | `1507900` |
| `oa_shares` | int | 不可 | OA株数(株)。無ければ0 | `271100` |
| `unit` | int | 可 | 売買単位 | `100` |
| `outline_url` | str | 可 | 会社概要PDFの絶対URL | `"https://www.jpx.co.jp/listing/stocks/new/t13vrt000002pyr9-att/12UNITECFOODS-Outline.pdf"` |
| `outline_status` | str | 不可 | `"pending"`(未取得)/ `"ok"` / `"error"`(上限回数失敗)/ `"none"`(URLが無い) | `"ok"` |
| `outline_attempts` | int | 不可 | PDF取得・解析を試みた回数 | `1` |
| `listed_shares` | int | 可 | 上場時発行済株式総数(株) | `6300000` |
| `industry` | str | 可 | 業種(会社概要PDFの「業種別分類」) | `"卸売業"` |
| `business` | str | 可 | 事業の内容(改行・空白を除去した全文。切り詰めは表示時) | `"素材販売（食品原料、食品添加物）、素材加工製品（ブレンド及びその他加工）の製造販売、ODM（食品・化粧品）、商品開発コンサルティング（食品）"` |
| `lead_manager` | str | 可 | 主幹事(会社概要PDFの「幹事取引参加者」) | `"野村證券㈱"` |
| `first_seen_at` | str (ISO8601 JST) | 不可 | 初めて保存した時刻 | `"2026-12-14T18:00:21+09:00"` |
| `updated_at` | str (ISO8601 JST) | 不可 | JPX由来の値が最後に変わった時刻 | `"2026-12-14T18:00:21+09:00"` |
| `missing_since` | str (ISO8601 JST) | 可 | JPXページから消えたのを最初に検知した時刻。載っていれば null | `null` |

PDF由来の4項目(`listed_shares` / `industry` / `business` / `lead_manager`)は、取れたものだけ入れ、取れなかったものは null。
4項目のうち `listed_shares` が取れれば `outline_status="ok"` とする(他3つは null でも ok)。

#### `data/ipo/notified.json`(git管理、Actionsがcommit)

送信済みマーカー。上場日 → 種類 → 送信時刻。

```json
{
  "2026-12-22": {"preview": "2026-12-21T18:00:31+09:00", "morning": "2026-12-22T07:30:12+09:00"}
}
```

送っていない種類はキー自体を持たない。ファイルが無ければ `{}` として扱う。

### 4.4 起動タイミングの実測(なぜ外部cronか)

`gh run list` で確認した、このアカウントの Actions `schedule` の実際の起動時刻(2026-12-08〜12-12、JST):

| ワークフロー | 設定 | 実際の起動 |
|---|---|---|
| nikkei_forecast `forecast` | 平日 6:47〜8:27 に6枠 | 11:54〜21:00(**5〜13時間遅れ**) |
| disclosure_radar `pts` | 平日 17:45 / 20:00 / 23:00 | 翌日 05:51〜15:55(**約12〜17時間遅れ**) |
| disclosure_radar `ir` | 30分ごと | 1日1〜2回しか起動しない |

一方 `workflow_dispatch`(API/手動起動)は作成と同時に開始し、15〜60秒で完了している(pts・nikkei_forecastの実績)。
したがって、**時刻に意味がある通知は `schedule` に頼らず、外部cronから `workflow_dispatch` で起動する**。
`schedule` は外部cronが止まったときの保険として残すが、遅れて起動した回は §5.3 の時間窓チェックで通知せず、
データ蓄積だけ行う。

### 4.5 データのエッジケース

| ケース | 扱い |
|---|---|
| テクニカル上場(会社名末尾 `*`) | 解析段階で捨てる。保存も通知もしない |
| 直接上場(公開価格セルが `200（注9）`) | `direct_listing=true`、`reference_price=200`、`offer_price=null`。吸収金額・想定時価総額・売出比率は null。通知はする(§5.5の文面) |
| 上場日が日付1つでない(期間表記等) | `listing_date=null`、`listing_date_raw` に生テキスト。通知しない。後で確定日に変わったら上書きされ、通知対象になる |
| 仮条件・公開価格が `-`(未決定) | 該当フィールド null。前営業日の時点では通常決まっている(公開価格決定は上場の約1週間前)が、null でも通知はする(表示は「公開価格 未定(仮条件 1,180〜1,250円)」、仮条件も null なら「公開価格 未定」) |
| 公募が `-` | `public_shares=0`(売出のみのIPO。例 676A スマートニュース) |
| 売出が `(OA246)` | `secondary_shares=0`、`oa_shares=246000` |
| 売出が `-` | `secondary_shares=0`、`oa_shares=0` |
| 千株の小数(`1,507.9`) | カンマ除去 → `float` → `int(round(x * 1000))`。浮動小数誤差で1株ずれる値があるので必ず `round` |
| 全角数字・全角括弧 | 数値セルは `unicodedata.normalize("NFKC", s)` してから解析する(`（注9）` → `(注9)`、`～` は NFKC で `~` になる) |
| 会社名に「代表者インタビュー」リンクが続く | 1つ目の `<a>` のテキストだけを会社名にする |
| HTMLエンティティ | BeautifulSoup の `get_text()` で解決される。正規表現でHTMLを直接読まない |
| JPXページから行が消えた | 既存レコードは削除しない。`missing_since` に検知時刻を入れる(上場中止・延期、または約1年経過による掲載終了)。`listing_date` が未来の行が消えた場合は中止の可能性が高い。**`missing_since` が入っているレコードは通知しない**。再び現れたら null に戻す |
| 上場日が変わった(延期) | `listing_date` を上書きする。`notified.json` は上場日キーなので、新しい上場日で改めて通知される |
| 同じ上場日に複数社 | 普通にある(2026-12-18は3社)。通知はまとめて1回(§5.5) |
| 会社概要PDFが取れない(404・タイムアウト・テキスト抽出失敗) | `outline_attempts += 1`。3回に達したら `outline_status="error"` にして以後取得しない。PDF由来項目は null のまま通知する |
| 会社概要PDFのテキストのラベルが字間スペース入り(`発 行 可 能 株 式 総 数`) | 半角・全角スペースとタブを全部取り除いてから正規表現をかける(改行は残す)。§5.2 |
| 休場日・年末年始 | §5.1 の営業日判定で扱う。休場日には通知は発生しない |
| JPXページの取得失敗・解析結果0件・ヘッダーに「上場日」が無い | ページ構造の変化かブロック。例外を投げてジョブを失敗させる(exit 1)。静かに0件で終わらせない |
| JPXがGitHub ActionsのIPを弾く | フェーズ4で `workflow_dispatch` の実走で確認する。弾かれたら上の「取得失敗」で exit 1 になり気づける |

## 5. コアロジック仕様

すべての定数は `config/ipo.yml` に置き、コードに直書きしない(§6.2)。

### 5.1 営業日判定(`collector/ipo_calendar.py`)

```
def is_business_day(d):                         # d: datetime.date
    if d.weekday() >= 5: return False           # 土日
    if jpholiday.is_holiday(d): return False    # 祝日・振替休日
    if (d.month, d.day) in [(12, 31), (1, 1), (1, 2), (1, 3)]: return False   # 東証の年末年始休業
    return True

def next_business_day(d):   # d より後で最初の営業日(d自身は含まない)
def prev_business_day(d):   # d より前で最も近い営業日(d自身は含まない)
```

検算: `next_business_day(2026-12-25 金) == 2026-12-28 月`、`next_business_day(2026-12-30 水) == 2027-01-04 月`、
`next_business_day(2027-01-08 金) == 2027-01-12 火`(1/11は成人の日)、`prev_business_day(2026-12-22 火) == 2026-12-21 月`。

`jpholiday` は `requirements.txt` に `jpholiday>=1.0,<2` を追加する(1.0.3は Python 3.9以上。ローカル3.9・Actions 3.11で動く)。

### 5.2 解析

#### JPXページ → レコード(`collector/sources/jpx_ipo.py: parse_new_listings(html) -> list`)

1. BeautifulSoupで `table` を1つ取得。`thead` のテキストに `上場日` が無ければ `ValueError`
2. `tbody` の `tr` を順に2つずつ組にする(行数が奇数なら `ValueError`)
3. 1行目のセル0の `get_text("\n")` を改行で分割し、空要素を除いた1つ目を `listing_date_raw`(strip)、
   2つ目から `(\d{4})/(\d{2})/(\d{2})` を探して `approval_date`
4. `listing_date_raw` を NFKC 正規化して `^\d{4}/\d{2}/\d{2}$` に一致すれば `listing_date`、しなければ null
5. 会社名: セル1の1つ目の `<a>` のテキストを strip したもの(`<a>` が無ければセルテキスト)。それが `*` で終われば
   テクニカル上場としてこの組を捨てる(実測では `*` は `<a>` の中にある: `<a href="...">（株）ASNOVA Companies *</a>`)
6. 数値セルは NFKC → strip。`-`・空文字は「値なし」
7. 仮条件: `(\d[\d,]*)\s*[~〜]\s*(\d[\d,]*)` で下限・上限(実測の区切りは全角チルダ U+FF5E で、NFKC後は `~`。波ダッシュ U+301C はNFKCで変わらないので正規表現側で受ける)
8. 公開価格: `(注9)` を含めば `direct_listing=true` で数字部分を `reference_price`。含まなければ数字を `offer_price`
9. 売出セル: `^([\d,.]*)\s*(?:\(OA([\d,.]+)\))?$`。グループ1が空なら売出0、グループ2が無ければOA 0
10. `outline_url`: 1行目セル3の `<a href>`。`/` 始まりなら `https://www.jpx.co.jp` を前置。無ければ null

実例(2026-12-12のページ、711A): `{"code": "711A", "company": "ユニテックフーズ（株）", "market": "スタンダード",
"listing_date": "2026-12-22", "approval_date": "2026-11-18", "direct_listing": false, "price_range_low": 1180,
"price_range_high": 1250, "offer_price": 1250, "reference_price": null, "public_shares": 300000,
"secondary_shares": 1507900, "oa_shares": 271100, "unit": 100, ...}`

2026-12-12のページは118行(59組)、うちテクニカル上場が10組なので、解析結果は**49件**になる。

#### 会社概要PDF → 4項目(`parse_outline_text(text) -> dict`)

`pypdf.PdfReader` で全ページの `extract_text()` を改行で連結し、`re.sub(r"[ \t　]+", "", text)` で
スペース類を除去(改行は残す)してから:

| 項目 | 正規表現 | 後処理 |
|---|---|---|
| `listed_shares` | `上場時発行済株式総数([\d,]+)株` | カンマ除去して int |
| `industry` | `業種別分類・コード\s*(.+?)・(?=[0-9A-Z]{4})` | そのまま(例 `卸売業`、`情報・通信業`)。業種名に「・」を含むので銘柄コード直前の「・」まで取る。値がラベルの次の行に来るPDFもある(実装時の実測で判明、500A等12件) |
| `lead_manager` | `幹事取引参加者(.+)` | 1行目のみ。空なら null |
| `business` | `事業の内容(.+?)業種別分類`(`re.S`) | 改行を除去 |

実例(711AのPDF): `listed_shares=6300000`、`industry="卸売業"`、`lead_manager="野村證券㈱"`。

### 5.3 いつ何を送るか(`collector/ipo_run.py: due_notifications(now, records, marks, cfg) -> list`)

純粋関数にしてテストする。`now` はJSTの `datetime`。

```
today = now.date(); t = now.strftime("%H:%M")
due = []
if is_business_day(today):
    if cfg.preview_window[0] <= t <= cfg.preview_window[1]:          # "12:00" <= t <= "23:59"
        D = next_business_day(today)
        if targets(records, D) and "preview" not in marks.get(D.isoformat(), {}):
            due.append(("preview", D))
    if cfg.morning_window[0] <= t <= cfg.morning_window[1]:          # "06:00" <= t <= "10:59"
        D = today
        if targets(records, D) and "morning" not in marks.get(D.isoformat(), {}):
            due.append(("morning", D))
return due

def targets(records, D):
    return [r for r in records
            if r["listing_date"] == D.isoformat() and r["missing_since"] is None]
```

時刻は "HH:MM" 文字列で比較してよい(ゼロ詰め2桁なので辞書順=時刻順)。

窓の意図: 前日通知は前営業日の昼以降ならいつ送ってもよく、日付が変わったら送らない(深夜に遅れて起動した
`schedule` 実行が「明日上場」を当日に送る事故を防ぐ)。当日朝通知は寄り付き後も初値決定前なら意味があるので
10:59まで許す。前日通知を送り損ねても当日朝通知は独立に送られる。

例: `now=2026-12-21 18:00`(月)→ `[("preview", 2026-12-22)]`。`now=2026-12-22 07:30` →
`[("morning", 2026-12-22)]`。`now=2026-12-19 18:00`(土)→ `[]`。`now=2026-12-11 18:00`(金)→
D=2026-12-14(月)、対象は 12/14 上場の銘柄(このページには無いので `[]`)。

### 5.4 派生指標(`collector/ipo_notify.py: metrics(rec, cfg) -> dict`)

```
total = public_shares + secondary_shares + oa_shares
price = offer_price                              # 直接上場・未定なら None
absorb = price * total            if price and total > 0          else None   # 円
mcap   = price * listed_shares    if price and listed_shares      else None   # 円
sell_ratio = (secondary_shares + oa_shares) / total if total > 0  else None
upper  = (price is not None and price_range_high is not None and price == price_range_high)
tier   = None if absorb is None else
         "軽量" if absorb < cfg.tier_light_below_oku * 1e8 else
         "大型" if absorb >= cfg.tier_large_from_oku * 1e8 else "中型"
```

検算(711A): total = 300,000 + 1,507,900 + 271,100 = 2,079,000。absorb = 1,250 × 2,079,000 = 2,598,750,000円 → **26.0億円**、
mcap = 1,250 × 6,300,000 = 7,875,000,000円 → **78.8億円**、sell_ratio = 1,779,000 / 2,079,000 = 0.8557 → **85.6%**、
upper = True(1,250 == 1,250)、tier = 中型。

億円の表示は `"{:,.1f}億円".format(yen / 1e8)`、千株は `"{:,.1f}".format(shares / 1000)` の末尾 `.0` を落とす
(`300000` → `300`、`1507900` → `1,507.9`)、率は `"{:.1f}%".format(x * 100)`。

### 5.5 通知の文面

#### 前日通知(preview)

1上場日につき1メッセージ(銘柄が10社を超えたら10社ずつ分割)。`content` に見出し、銘柄ごとに embed 1つ。
並び順は吸収金額の昇順(軽い順、null は末尾)→ code 昇順。

見出し(`content`):
- D が today の翌日なら `📅 **明日 12/22(火) 上場 1社**`
- そうでなければ `📅 **次の営業日 12/14(月) 上場 2社**`
- 曜日は `"月火水木金土日"[D.weekday()]`

embed:

```
title: 🆕 [711A] ユニテックフーズ（株） | スタンダード
url:   https://kabutan.jp/stock/?code=711A
description:
  公開価格 **1,250円**(仮条件 1,180〜1,250円・**上限で決定**)
  想定時価総額 **78.8億円** ・ 吸収金額 **26.0億円**(中型)
  公募 300千株 / 売出 1,507.9千株 / OA 271.1千株(売出比率 85.6%)
  業種 卸売業 ・ 主幹事 野村證券㈱
  事業 素材販売（食品原料、食品添加物）、素材加工製品（ブレンド及びその他加工）の製造販売、ODM（食品・化粧品…
  [会社概要PDF](https://www.jpx.co.jp/listing/stocks/new/t13vrt000002pyr9-att/12UNITECFOODS-Outline.pdf)
color: 軽量 0xE53935 / 中型 0xFB8C00 / 大型 0x1E88E5 / 区分なし 0x757575
footer: JPX新規上場会社情報より ・ 参考情報(売買推奨ではありません)
```

行ごとの規則:
- 1行目: 上限決定でなければ `・上限で決定` を付けない。下限で決まったら `・**下限で決定**`。公開価格 null は §4.5 の表記。
  直接上場は `直接上場(公募・売出なし)・流通参考値段 200円`
- 2行目: 想定時価総額 null は `-`。吸収金額 null の行(直接上場・未定)は `想定時価総額 -` だけにして吸収金額と区分を出さない
- 3行目: 直接上場では出さない
- 4行目: 業種・主幹事が両方 null なら行ごと出さない。片方 null はその項目を `-`
- 5行目: `business` を `cfg.business_max_chars`(60)文字で切り、切ったら末尾に `…`。null なら行ごと出さない
- 6行目: `outline_url` が null なら出さない
- description は2000文字、title は250文字で切る(既存 `_to_ir_embed` と同じ上限)

#### 当日朝通知(morning)

embed なし、`content` のテキスト1通。2000文字を超える場合は銘柄の行単位で分割して複数通にする。並び順は preview と同じ。

```
🔔 **本日 12/22(火) 上場 1社**(初値決定までは成行注文不可)
・[711A] ユニテックフーズ（株） スタンダード 公開価格1,250円 吸収26.0億(中型) 時価総額78.8億 <https://kabutan.jp/stock/?code=711A>
```

URLを `<>` で囲むのは Discord のリンクプレビューを出さないため。直接上場は `公開価格1,250円 吸収26.0億(中型)` の代わりに
`直接上場 参考値段200円`。null の項目は `-`。

#### テスト送信

`--test-send YYYY-MM-DD` のときは preview と morning の両方を、見出しの先頭に `【テスト】` を付けて送る。マーカーは書かない。

### 5.6 1回の実行の流れ(`collector/ipo_run.py: main()`)

```
1. load_dotenv()(collector.run から import)。cfg = config/ipo.yml
2. now = --now があればそれ(JSTとして解釈)、無ければ datetime.now(JST)
3. html = fetch_new_listings_html(cfg)          # 失敗は例外 → exit 1
   parsed = parse_new_listings(html)            # 0件なら例外 → exit 1
4. records = load_listings(); records, stats = upsert(records, parsed, now)
5. PDF未取得(outline_status == "pending" かつ outline_url あり)を listing_date 昇順に最大 cfg.outline_max_per_run 件、
   cfg.outline_interval_sec 秒間隔で取得・解析して records を更新
6. save_listings(records)                       # 通知の成否にかかわらずここで保存
7. --test-send なら送って終了(マーカーなし)
8. due = due_notifications(now, records, marks, cfg)
9. 各 (kind, D) について payloads を作り、--no-notify なら標準出力に payload のJSONを出すだけ。
   そうでなければ送信し、全payloadが成功したら marks[D][kind] = now.isoformat(timespec="seconds") → save_marks
10. ログ: "[ipo] 解析 49件(新規 1 / 更新 0 / 消失 0) PDF取得 1件 通知 preview:2026-12-22" を1行出す
```

`DISCORD_WEBHOOK_URL_IPO` が未設定のときは `[ipo] DISCORD_WEBHOOK_URL_IPO 未設定のため通知スキップ` を出して
マーカーを書かずに正常終了する。他のWebhook URLにはフォールバックしない。送信が失敗したら(200/204以外)、
それまでに送れた分も含めてマーカーは書かずに exit 1(次回の実行で再送される。重複は許容する)。

`upsert` の規則: `code` で突合。新規は `first_seen_at=updated_at=now`、`outline_status` は URL があれば `"pending"`、
無ければ `"none"`、`outline_attempts=0`。既存はJPX由来フィールドのどれかが変わったときだけ上書きして `updated_at=now`
(`outline_url` が変わったら `outline_status="pending"`・`outline_attempts=0` に戻す)。今回の解析に無い既存レコードは
`missing_since` が null なら now を入れる。解析にあれば `missing_since=null`。

## 6. アーキテクチャとファイル構成

### 6.1 ファイル

```
disclosure_radar/
├── collector/
│   ├── ipo_run.py            [新規] エントリポイント。python -m collector.ipo_run
│   ├── ipo_calendar.py       [新規] 営業日判定
│   ├── ipo_store.py          [新規] listings.jsonl / notified.json の読み書きと upsert
│   ├── ipo_notify.py         [新規] 派生指標・Discord payload 生成・送信
│   └── sources/
│       └── jpx_ipo.py        [新規] JPXページ・会社概要PDFの取得と解析
├── config/ipo.yml            [新規]
├── data/ipo/                 [新規・Actionsがcommit] listings.jsonl / notified.json
├── backtest/
│   ├── prices.py             [変更] bars_for_code() を追加(既存関数は変更しない)
│   └── ipo_outcomes.py       [新規] 初値・騰落の後計算(ローカル専用)
├── tests/
│   ├── fixtures/jpx_new_20261212.html     [新規] フェーズ1で保存
│   ├── fixtures/jpx_outline_711A.txt      [新規] フェーズ2で保存(抽出済みテキスト)
│   ├── test_ipo_parse.py     [新規]
│   ├── test_ipo_calendar.py  [新規]
│   ├── test_ipo_run.py       [新規] due_notifications と upsert
│   └── test_ipo_notify.py    [新規]
├── .github/workflows/ipo.yml [新規]
├── requirements.txt          [変更] jpholiday>=1.0,<2 を追加
├── .env.example              [変更] DISCORD_WEBHOOK_URL_IPO を追記
├── README.md / CLAUDE.md     [変更] IPO通知の節を追加(§6.5)
```

公開関数:

| ファイル | 関数 | 説明 |
|---|---|---|
| `sources/jpx_ipo.py` | `fetch_new_listings_html(url, timeout=30) -> str` | User-Agent付きGET。200以外は `requests.HTTPError` |
| | `parse_new_listings(html) -> list` | §5.2。レコードはJPX由来フィールドのみ |
| | `fetch_outline_text(url, timeout=30) -> str` | PDFを取得して全ページのテキストを連結 |
| | `parse_outline_text(text) -> dict` | §5.2。キーは4項目(取れなければ値 None) |
| `ipo_calendar.py` | `is_business_day(d)` / `next_business_day(d)` / `prev_business_day(d)` | §5.1 |
| `ipo_store.py` | `load_listings(path=LISTINGS_PATH) -> list` / `save_listings(records, path=LISTINGS_PATH)` | §4.3 |
| | `upsert(records, parsed, now) -> (records, stats)` | stats は `{"new": n, "updated": n, "missing": n}` |
| | `load_marks(path=MARKS_PATH) -> dict` / `save_marks(marks, path=MARKS_PATH)` | |
| `ipo_notify.py` | `metrics(rec, cfg) -> dict` | §5.4 |
| | `build_preview_payloads(D, recs, today, cfg, test=False) -> list` | Discord payload(dict)のリスト |
| | `build_morning_payloads(D, recs, cfg, test=False) -> list` | 同上 |
| | `send_payloads(payloads, webhook_url) -> None` | `collector.notify._post_with_retry` で順に送り、2通目以降は1秒空ける。失敗で `RuntimeError` |
| `ipo_run.py` | `due_notifications(now, records, marks, cfg) -> list` | §5.3 |
| | `main()` | 引数 `--no-notify` / `--now YYYY-MM-DDTHH:MM` / `--test-send YYYY-MM-DD` |

`JST` は `collector.sources.edinet` から import する。新しいHTTPクライアントやWebhook送信関数は作らない。

### 6.2 `config/ipo.yml`

```yaml
# IPO上場予定通知の設定(設計書: docs/設計書_IPO通知.md)
ipo:
  source_url: https://www.jpx.co.jp/listing/stocks/new/index.html
  preview_window: ["12:00", "23:59"]   # 前営業日のこの時間帯なら前日通知を送る
  morning_window: ["06:00", "10:59"]   # 上場日のこの時間帯なら当日朝通知を送る
  outline_interval_sec: 1              # 会社概要PDFの取得間隔
  outline_max_attempts: 3              # この回数失敗したら outline_status=error
  outline_max_per_run: 60              # 1回の実行で取得するPDFの上限(初回は約49件)
  business_max_chars: 60
  tier_light_below_oku: 10             # 吸収金額(億円)がこれ未満なら軽量
  tier_large_from_oku: 50              # これ以上なら大型
```

### 6.3 `.github/workflows/ipo.yml`

既存 `pts.yml` と同じ形にする。違いだけ書く:

```yaml
name: ipo
on:
  workflow_dispatch: {}          # 本命: cron-job.org から起動(§6.4)
  schedule:                      # 保険(遅れて起動しても時間窓外なら通知しない)
    - cron: "23 9 * * 1-5"       # JST 18:23
    - cron: "53 22 * * 0-4"      # JST 07:53(UTCでは前日)
concurrency:
  group: ipo
  cancel-in-progress: false
permissions:
  contents: write
jobs:
  ipo:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps: checkout → setup-python 3.11(cache: pip)→ pip install -r requirements.txt →
      run: python -m collector.ipo_run
        env: DISCORD_WEBHOOK_URL_IPO: ${{ secrets.DISCORD_WEBHOOK_URL_IPO }}
      → データをcommit(if: always())
        git add data/ipo   # パスを限定する(他パイプラインのデータを巻き込まない)
        commit メッセージ: "IPO情報更新 ($(TZ=Asia/Tokyo date '+%Y-%m-%d %H:%M') JST)"
        git pull --rebase origin master && git push
```

`concurrency` で同時実行を防ぐので、`notified.json` の書き込みが競合することはない。

### 6.4 外部cron(cron-job.org)の設定 — ユーザーが行う作業

実装AIはこの手順を README に書くだけで、アカウント作成やトークン発行は行わない。

1. GitHub → Settings → Developer settings → Fine-grained tokens で新規作成。Repository access は
   `nanakahorii7/disclosure_radar` のみ、Permissions は **Actions: Read and write** のみ。有効期限は最長(1年)にし、
   期限をカレンダーに入れる
2. cron-job.org でジョブを4つ作る(タイムゾーン Asia/Tokyo、月〜金):
   18:00 / 21:00 / 07:30 / 08:30
3. 各ジョブの設定: URL `https://api.github.com/repos/nanakahorii7/disclosure_radar/actions/workflows/ipo.yml/dispatches`、
   メソッド POST、ヘッダー `Authorization: Bearer <PAT>` / `Accept: application/vnd.github+json` /
   `X-GitHub-Api-Version: 2022-11-28`、ボディ `{"ref":"master"}`。成功時の応答は **HTTP 204**
4. cron-job.org の「失敗時に通知」をONにする(PAT期限切れで401になったら気づける)

18:00 は引け後に翌日の準備ができる時刻、7:30 は寄り付き前に見られる時刻。21:00 と 8:30 は再試行枠。18:00 / 7:30 で送れていればマーカーで何もしない。

### 6.5 ドキュメント更新

- `CLAUDE.md` の「プロジェクトの約束事」に1項目追加: IPO通知は別パイプライン `python -m collector.ipo_run`
  (`--no-notify` / `--now` / `--test-send`)、設計書・設定・Actions・データの場所、**起動は cron-job.org からの workflow_dispatch**
- `CLAUDE.md` の `.env` 一覧に `DISCORD_WEBHOOK_URL_IPO` を追加
- `README.md` に §6.4 の手順を「IPO通知の起動設定」として載せる

## 7. 将来の検証のためのデータ蓄積

今回はユーザーの判断で**合格基準つきのバックテストは行わない**。通知は情報提供であり、売買ルールを含まないため。
代わりに、あとで「どんなIPOが初値後に上がりやすいか」を検証できる材料を揃える。

### 7.1 蓄積するもの

- 上場予定情報: `data/ipo/listings.jsonl`(§4.3)。Actionsが実行のたびに更新する。JPXページには約10か月分が載っているので、
  初回実行で2026-02以降の約49社が一度に入る
- 株価: 保存しない。J-Quantsからいつでも過去分を取れるので、必要なときに `backtest/ipo_outcomes.py` で計算する

### 7.2 `backtest/ipo_outcomes.py`(ローカル専用)

実行: `.venv/bin/python -m backtest.ipo_outcomes`(引数なし)。出力: `backtest/out/ipo_outcomes.csv`(gitignore済み)と標準出力のサマリー。

対象: `listing_date` が今日以前で `missing_since` が null または `missing_since > listing_date` のレコード。

`backtest/prices.py` に追加する関数:

```
def bars_for_code(code5, start, end):
    """J-Quants v2 /equities/bars/daily?code=..&from=..&to=.. の行リスト(Date昇順)。
    end が今日より前なら cache/bars_code/{code5}_{start}_{end}.json にキャッシュする。
    認証・429リトライ・pagination_key のループは既存 _fetch と同じ書き方にする。"""
```

各銘柄について `bars_for_code(code + "0", listing_date, listing_date + 20日)` を取り:

```
rows = [r for r in bars if r["Date"] >= listing_date]
first = 最初の r で r["O"] is not None かつ (r["Vo"] or 0) > 0 のもの     # 初値日
days_to_first = rows の中での first の位置(0なら上場日に初値)
first_price = first["O"]                      # 公開価格と比べるので調整前の O を使う
first_return = first_price / offer_price - 1  # offer_price が null(直接上場)なら reference_price で計算し、列 basis を "reference" にする
d0_close_ret = first["AdjC"] / first["AdjO"] - 1
dN_close_ret (N=1..5) = 初値日から N 営業日後(rows 上で N 行後)の AdjC / first["AdjO"] - 1。行が無ければ空欄
first_day_upper_limit = first["UL"] == "1"    # 初値日にストップ高
```

CSV列: `code, company, market, listing_date, offer_price, basis, absorb_oku, mcap_oku, sell_ratio, tier, upper_decided,
same_day_count, lead_manager, days_to_first, first_date, first_price, first_return, d0_close_ret, d1_close_ret, ..., d5_close_ret,
first_day_upper_limit`。率は小数(0.0034 形式)で出す。

標準出力: 件数、`first_return` の平均・中央値、`d5_close_ret` の平均・中央値と勝率(>0の割合)を、全体と規模区分別に表で出す。
N<30 のグループには `(N<30: 参考値)` を付ける。

検算: 674A(Beyont、2026-12-11上場、公開価格2,050円)は J-Quants の上場日の行が `O=2057, C=2557, UL="1"` なので、
`days_to_first=0`、`first_return = 2057/2050 - 1 = +0.34%`、`d0_close_ret = 2557/2057 - 1 = +24.3%`、`first_day_upper_limit=True`。

注意:
- 初値持ち越しの日の J-Quants の行は、**行はあるが `O`/`H`/`L`/`C`/`Vo`/`AdjO`/`AdjC` がすべて null**(実装時に 554A・598A で実測)。
  上の `first` の定義でそのまま扱える
- 上場後に株式分割があった銘柄は `O`(調整前)と `AdjO` がずれる。`first_return` は調整前同士、`dN` は調整済み同士で計算するので、
  混ぜないこと

## 8. エラーハンドリングと異常系

| 障害 | 挙動 | ログ |
|---|---|---|
| JPXページ取得失敗(HTTPエラー・タイムアウト) | 例外のまま exit 1。データもマーカーも更新しない | Actionsの失敗としてGitHubからメールが届く |
| JPXページ解析0件・構造変化 | `ValueError` で exit 1 | 例外メッセージに「JPXページの構造が想定と違う」と書く |
| 会社概要PDFの失敗 | その銘柄だけ `outline_attempts+1`。処理は続行 | `[ipo] 会社概要PDF取得失敗 711A (2/3): <例外>` |
| Webhook未設定 | 通知スキップ・正常終了 | §5.6 |
| Discord送信失敗 | listings は保存済み。マーカーを書かず exit 1 | `[ipo] Discord送信失敗 HTTP 400 preview 2026-12-22` |
| `listings.jsonl` が壊れている(JSONとして読めない行) | 例外で exit 1(黙って捨てると蓄積が消える) | 行番号を出す |
| 時間窓外の実行 | 何も送らない。正常 | `[ipo] 通知対象なし(時間窓外または送信済み)` |
| cron-job.org 停止・PAT期限切れ | Actions の `schedule` 起動でデータ蓄積は続く(通知は遅れて窓外なら送られない) | cron-job.org の失敗通知で気づく |

## 9. 実装フェーズ計画

各フェーズの最初に `git fetch && git checkout master && git pull`、作業は `feature/ipo-notify` ブランチで行う。
コマンドはすべてリポジトリ直下で実行する。

### フェーズ1: JPXページの取得と解析

作るもの: `collector/sources/jpx_ipo.py`(取得・`parse_new_listings`)、`collector/ipo_store.py`、`tests/test_ipo_parse.py`、フィクスチャ。

フィクスチャの保存(ページは日々変わるので、テストは保存したHTMLに対して行う):

```bash
curl -s -A "Mozilla/5.0" -o tests/fixtures/jpx_new_20261212.html https://www.jpx.co.jp/listing/stocks/new/index.html
```

※ 保存日が2026-12-12でなければファイル名を実際の日付にし、テストの期待件数と711Aの値は保存したHTMLを見て合わせる
(711Aが載っていればその値は §5.2 の実例と一致するはず)。

完了条件・確認:

```bash
.venv/bin/python -m pytest tests/test_ipo_parse.py -q
```

テストに含めるケース: 件数(2026-12-12版なら49件)、711Aの全フィールド(§5.2の実例)、テクニカル上場(640A)が含まれないこと、
直接上場 646A が `direct_listing=True, reference_price=200, offer_price=None`、公募 `-` の 676A が `public_shares=0`、
売出 `(OA246)` の 542A が `secondary_shares=0, oa_shares=246000`、`upsert` の新規・更新・消失。

### フェーズ2: 会社概要PDF

作るもの: `fetch_outline_text` / `parse_outline_text`、フィクスチャのテキスト。

```bash
.venv/bin/python -c "from collector.sources.jpx_ipo import fetch_outline_text as f; open('tests/fixtures/jpx_outline_711A.txt','w',encoding='utf-8').write(f('https://www.jpx.co.jp/listing/stocks/new/t13vrt000002pyr9-att/12UNITECFOODS-Outline.pdf'))"
.venv/bin/python -m pytest tests/test_ipo_parse.py -q
```

期待: 711A で `listed_shares=6300000, industry="卸売業", lead_manager="野村證券㈱"`、`business` が「素材販売」で始まる。

### フェーズ3: 営業日・送信判定・文面

作るもの: `ipo_calendar.py`、`ipo_notify.py`、`ipo_run.py`、`config/ipo.yml`、テスト3本、`requirements.txt` に jpholiday。

```bash
.venv/bin/pip install "jpholiday>=1.0,<2"
.venv/bin/python -m pytest tests/ -q
.venv/bin/python -m collector.ipo_run --no-notify --now 2026-12-17T18:00
```

期待: 全テスト成功(既存テストも含めて落ちないこと)。最後のコマンドは会社概要PDFを約49件(1秒間隔で約1分)取得したあと、 2026-12-18 上場の3社(686A / 688A / 710A)の
preview payload のJSONが標準出力に出て、`data/ipo/listings.jsonl` が作られ、`data/ipo/notified.json` は作られない。
ローカル実行で作られた `data/ipo/` は**コミットしない**(`git checkout -- data/ipo 2>/dev/null; rm -rf data/ipo` で消す)。データはActionsだけがcommitする。

### フェーズ4: 実送信とActions

ユーザーに依頼すること(実装AIは行わない): Discordで IPO 用チャンネルを作りWebhookを発行 → `.env` に `DISCORD_WEBHOOK_URL_IPO=` を追加、
リポジトリsecret `DISCORD_WEBHOOK_URL_IPO` を登録。

```bash
.venv/bin/python -m collector.ipo_run --test-send 2026-12-22
```

期待: IPOチャンネルに「【テスト】」付きの前日通知(711Aのembed、§5.5の文面どおり)と当日朝通知が届く。

ワークフローを push して PR をマージした後(`workflow_dispatch` はデフォルトブランチにあるワークフローしか起動できない):

```bash
gh workflow run ipo.yml --ref master && sleep 60 && gh run list --workflow ipo.yml --limit 1
```

期待: `success`。`data/ipo/listings.jsonl` が master に commit されている(JPXがActionsのIPを弾いていないことの確認)。

### フェーズ5: 外部cronと後計算

- ユーザーが §6.4 の設定を行う。翌平日の 18:00 に通知が届き(対象があれば)、`gh run list --workflow ipo.yml` に
  `workflow_dispatch` の実行が 18:00〜18:02 に並ぶことを確認
- `backtest/ipo_outcomes.py` と `bars_for_code` を実装して実行:

```bash
.venv/bin/python -m backtest.ipo_outcomes && head -3 backtest/out/ipo_outcomes.csv
```

期待: 674A の行が §7.2 の検算どおり(`first_return` ≈ 0.0034、`d0_close_ret` ≈ 0.2431、`first_day_upper_limit` True)。

## 10. 受け入れ基準

- [ ] `pytest tests/ -q` が全件成功(既存テストを含む)
- [ ] テクニカル上場が listings にも通知にも出ない
- [ ] 前営業日 18:00 台に前日通知、上場日 7:30 台に当日朝通知が IPO専用チャンネルに届く。同じ上場日・同じ種類は1回だけ
- [ ] 時間窓外の実行(遅れて起動した `schedule` 等)では通知しない
- [ ] 月曜上場の前日通知が金曜に「次の営業日」で届く。祝日・年末年始に通知が出ない
- [ ] 711A の文面が §5.5 と一致(公開価格・想定時価総額78.8億・吸収26.0億・売出比率85.6%)
- [ ] `DISCORD_WEBHOOK_URL_IPO` 以外の Webhook に送らない。未設定時は送らずに正常終了
- [ ] `collect` / `pts` / `ir` ワークフローとその設定・関数を変更していない(`backtest/prices.py` は関数追加のみ)
- [ ] `.env`・PAT・Webhook URL がコミットに含まれない。`JQUANTS_API_KEY` を Actions secret に登録していない
- [ ] `backtest/ipo_outcomes.py` が CSV を出し、674A の検算が合う
- [ ] CLAUDE.md・README・`.env.example` が更新されている

## 11. 落とし穴・やってはいけないこと

- **Actions の `schedule` を本命の起動手段にしない**。実測で5〜17時間遅れる(§4.4)。本命は cron-job.org → `workflow_dispatch`
- **時間窓チェックを省かない**。省くと、遅れて深夜に起動した実行が「明日上場」を当日に送る
- JPXの表は**1銘柄2行**。`tr` を1行1銘柄として読むと列がずれる
- 千株を株に直すときは `int(round(float(x) * 1000))`。`int(float(x) * 1000)` は値によって1株ずれる(例 `int(float("4.35") * 1000)` は 4349)
- `200（注9）` を公開価格として扱わない(直接上場の流通参考値段)。吸収金額・売出比率は null
- 会社名セルの「代表者インタビュー」を会社名に混ぜない
- テクニカル上場の判定を忘れて持株会社化(例 キューデンホールディングス 642A)を「IPO」として通知しない
- 会社概要PDFのラベルは字間にスペースが入ることがある。スペースを除去してから正規表現をかける(改行は残す)
- J-Quants には JPX の4文字コードに `"0"` を付けて5桁で投げる(`711A` → `711A0`)。数字だけのコード(`67400`)と取り違えない
- J-Quants は v2(`x-api-key`)。v1 のトークン取得フローを書かない。**Actions では J-Quants を使わない**
- 公開価格との比較(初値騰落率)は調整前の `O`、上場後の騰落は調整済み `AdjO`/`AdjC`。混ぜない
- 既存の `send_discord` / `send_pts_alerts` / `send_ir_alerts` を書き換えない。送信は `_post_with_retry` を再利用する
- コードは Python 3.9 で動く書き方にする(ローカル `.venv` は3.9、Actions は3.11)。ウォルラス演算子・`list[str]` 型注釈は使わない
- ワークフローの `git add` は `data/ipo` に限定する(他パイプラインの途中データを巻き込まない)
- `cache/`・`backtest/out/` をコミットしない(publicリポジトリ)
- 頼まれていない通知(上場承認・初値決定など)を「ついでに」足さない
