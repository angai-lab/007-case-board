# 仕様: case-board(案件台帳)

Excel で持っている案件の管理表を取り込み、社内の数人〜20人がブラウザで同時に使える台帳にするローカルのツール。
**AI を使わない。インターネットにつながない。** すべて決まった処理。

この文書が、ふるまいの正本。条文は §番号で呼ぶ。受入条件 C01〜C16 は README にある。

## §1 構成

- Python 3.11 以上。依存は openpyxl と defusedxml だけ(Excel を読み書きするため)。Web は標準ライブラリの `http.server`(`ThreadingHTTPServer`)、データベースは標準ライブラリの `sqlite3`。
- パッケージ `src/case_board/`。入口は `python -m case_board` と、コマンド `case-board`。
- データの置き場所(以下「データフォルダ」)は起動のときに `--data <フォルダ>` で渡す。中身:
  - `board.toml` … 設定(§2)。`init` のとき見本からコピーする。
  - `board.db` … SQLite。
  - `imports/` … 取り込みの報告(§4)。
  - `outbox/<基準日>/` … 知らせる文の下書き(§8)。
  - `exports/` … 書き出した Excel(§10)。
  - `logs/case-board.log` … 処理の記録(§13)。
- 業務の言葉(項目の名前、状態の名前)は `board.toml` と見本にだけ置く。`src/` に書かない(`tests/test_lint.py` が確かめる)。

## §2 設定(board.toml)

```toml
[board]
name = "案件台帳"            # 画面の見出し
approach_days = 3            # 期限間近の日数
stale_days = 14              # 止まったままと見なす日数
page_size = 50

[[fields]]                   # 列。並びが画面と Excel の並び
key = "case_no"              # プログラムの中の名前(英数字)
label = "案件番号"            # Excel の見出し・画面の表示
type = "key"                 # key / text / longtext / int_yen / date / month / choice / owner / status
required = true
max_len = 20
# choice のとき: choices = ["…", "…"]
# 見出しの別名(取り込みのとき、どれでも受ける): aliases = ["No", "案件No"]

[statuses]
order = ["…", "…"]           # 進む順
terminal = ["…", "…"]        # 終わりの状態(期限・止まったままの判定から外す)

[[transitions]]              # 進む遷移。担当以上が行える
from = "…"; to = "…"
[[back_transitions]]         # 戻す遷移。まとめ役以上が、理由を書いたときだけ
from = "…"; to = "…"

[summary]
month_field = "…"            # 月別の集計に使う month/date の項目の key
```

- type ごとの意味: `key` は案件を一意に決める番号(1つだけ)、`owner` は担当(利用者のログイン名か表示名で照らす、1つだけ)、`status` は状態(1つだけ)、`int_yen` は金額(整数、円、0以上。1つだけを「金額」として集計に使う。`amount = true` を付けた項目)、`date` は日付、`month` は年月、`choice` は選択肢、`text` は1行、`longtext` は複数行。
- 期限に使う項目は `due = true` を付けた date の項目(1つだけ)。
- 設定が壊れているとき(型の名前の誤り、key・owner・status が無い・2つある、遷移に無い状態がある)は、起動を止め、どの行のどこが悪いかを日本語で出す。

## §3 データベース

テーブル(すべて `STRICT`)。

- `users(id, login UNIQUE, display_name, role, pw_hash, failed_count, locked_until, active, created_at)` … role は `admin`(管理者)/`lead`(まとめ役)/`staff`(担当)/`viewer`(閲覧)。
- `cases(id, case_no UNIQUE, owner_login, status, amount, due, data_json, version, status_changed_on, created_at, updated_at, created_by, updated_by)` … `data_json` に設定の項目の値(すべて文字列か整数)。`version` は1から始め、保存のたびに1増やす。
- `audit(seq INTEGER PRIMARY KEY AUTOINCREMENT, at, actor, action, case_no, field, before, after, note, case_version)` … 変更の記録。`case_version` はその変更で案件が何版になったか(同時更新で断るとき、開いた版より後の変更を引くため。§6)。**トリガーで UPDATE と DELETE を断る**(`RAISE(ABORT, …)`)。すでにある `seq` での INSERT(`INSERT OR REPLACE` を含む)も BEFORE INSERT のトリガーで断る(REPLACE は DELETE のトリガーを通さずに古い行を消すため)。トリガーは台帳を開くたびに足す(古い台帳・戻した控えにも効かせる)。
- `held(id, import_id, row_no, kind, reasons_json, raw_json, resolved_at, resolved_by)` … 取り込みで保留にした行。kind は `invalid`(読めない)/`duplicate_in_file`/`differs`(台帳と差がある)。
- `imports(id, at, actor, file_name, file_sha256, rows_total, inserted, same, held, amount_excel, amount_checked, status)` … status は `dry_run` / `committed` / `aborted`。
- `sessions(token_sha256 PRIMARY KEY, user_id, csrf, expires_at)`

日時は ISO 8601 の文字列(秒まで、ローカル時刻にタイムゾーンを付ける)。日付は `YYYY-MM-DD`、年月は `YYYY-MM`。金額は INTEGER。浮動小数を使わない。

## §4 取り込み

`case-board import <xlsx> --data <フォルダ> --as <ログイン名>` は確かめるだけ(dry run)。`--commit` を付けたときだけ台帳に入れる。

1. ファイルを開く前に、大きさ(既定 20MB まで)と拡張子を見る。xlsx は defusedxml を有効にした openpyxl で、`read_only=True, data_only=True` で開く。数式のセルは、Excel が保存した値を使う(値が無ければ、その行は保留)。
2. 最初のシート(設定で名前を指定できる)の、最初に「見出しの行」と判断できた行を見出しとする(設定の label か aliases と、空白・全角半角を除いて一致する列が、必須の項目の半分以上ある行。上から10行まで探す)。必須の項目の列が無ければ、取り込みを止め、どの見出しが無いかを出す。必須でない項目の列が無いとき(`missing_fields`)と、どの項目にも当たらない見出し(`unmatched_headers`、列の記号つき。その列は読まない)は、報告と CLI に件数より先に出す。そのうち金額(`amount`)・期限(`due`)・`[summary]` の `month_field` の列が無いときは status を `aborted` にし、`--commit` でも台帳に何も入れない(値が全部空のまま突き合わせが 0 = 0 で合い、期限の一覧と月別の集計が黙って空になるため)。理由(`abort_reason`)は日本語で「何が・どう直すか」(見出しを label にそろえるか aliases に足す)。ほかの項目は知らせるだけ。
3. 見出しより下の、すべてのセルが空でない行を1件とする。各値を正規化する:
   - 前後の空白を取る。全角の英数字・記号を半角に(NFKC)。ただし `text`/`longtext` は NFKC をかけない(元の文字を残す)。
   - `int_yen`: 「1,200,000」「¥1,200,000」「1200000円」「120万」「120万円」「1.2万」を整数の円に。「約」「〜」などの曖昧な表記、負の数、小数の円は読めないとして保留。Excel の数値のセルは、整数でなければ保留。カンマは3桁ごとの正しい区切りだけ受ける(全角は NFKC のあと。「1,2,3」「12,34,5円」は保留)。上限は1兆円(1,000,000,000,000円、ちょうどは受ける)。超えれば保留(画面からは 400)。
   - `date`: Excel の日付の値、`2026/1/5`、`2026-01-05`、`2026年1月5日`、`R8.1.5`・`令和8年1月5日`(令和だけ。元年 = 1年)を受ける。令和は2019年5月1日から。それより前になる令和の書き方(`R1.1.1`・`令和元年4月30日`・`R0.…`、年月も同じ)は保留。年の無い「1月5日」・あり得ない日付は保留。
   - `month`: `2026/1`、`2026-01`、`2026年1月`、日付の値(その月)を受ける。
   - `choice`/`status`: 選択肢と、空白・全角半角を除いて一致すれば受ける。無ければ保留。
   - `owner`: 利用者のログイン名か表示名と一致すれば受ける。無ければ保留(利用者を先に登録する)。
   - `key`: 空なら保留。ファイルの中に同じ番号が2つ以上あれば、すべて保留(`duplicate_in_file`)。番号は NFKC と空白の除去のあとで比べ、英字の大文字と小文字は区別する(`C1` と `c1` は別の案件)。決めたうえでの扱い(番号の付け方は会社ごとに違い、大小を同じと見ると別の案件を重ねてしまうため)。
   - 必須の空欄、`max_len` 超えは保留。
4. 台帳にすでにある番号の行: 正規化した値がすべて同じなら `same`(数えるだけ)。1つでも違えば `differs` で保留(古い Excel で台帳を上書きしない。人が見て直す)。
5. 突き合わせ(dry run と commit の両方で出す):
   - 件数: `rows_total == inserted + same + held`。
   - 金額: 金額を読めた行の合計 `amount_excel` と、`inserted` の合計+`same` の合計+保留のうち金額を読めた行の合計 `amount_checked` が等しい。
   - どちらかが合わなければ status を `aborted` にし、台帳に何も入れない(プログラムの誤りの見張り)。§4.2 の列の欠けでも `aborted` になる。
6. commit は1つのトランザクションで行う。途中で失敗したら、何も入っていない状態に戻す。入れた案件は version=1、`status_changed_on` は取り込みの日、audit に `import` を1件ずつ残す。
7. 報告を `imports/<取り込みID>.md` と `.json` に書く(一時ファイル → 名前を変える)。中身: 見出しの照合(`missing_fields`・`unmatched_headers`)、止めたときの理由、件数、金額の突き合わせ、金額のセルが空でないのに読めなかった行の数(`amount_unreadable_rows`。値の無い数式を含む。この行の額は突き合わせのどちらの合計にも入らないので、数を見せて人が確かめる。CLI にも出す)、保留の一覧(行番号・列の見出し・理由)。理由の文は日本語で「何が・どう直すか」(例: 「5行目の『見込み金額』が『約100万』で、金額として読めません。数字で書いてください」)。
8. 保留の行は、画面の「保留」で見て、直して台帳に入れるか、捨てる(まとめ役以上)。どちらも audit に残す。

## §5 利用者・ログイン・権限

- `case-board init --data <フォルダ>` でデータフォルダを作り、最初の管理者を作る(パスワードは端末で2回入れる。`--password-stdin` で標準入力からも受ける。テスト用)。
- 利用者の追加・役割の変更・止める・パスワードの再設定は、管理者が画面か `case-board user …` で行う。
- パスワード: 12文字以上。`hashlib.scrypt`(n=2**14, r=8, p=1, 塩16バイト)で保存し、元に戻せない。比べるのは `hmac.compare_digest`。
- 5回続けて間違えたら15分断る。断っている間は、正しいパスワードでも断る。失敗は audit に `login_failed`(ログイン名だけ。入れたパスワードは残さない)。ログイン名の決まり(英小文字・数字・`. _ -`、32字まで)に合わない名前は、パスワードを打ち間違えた恐れがあるため、audit とログには `-` と残す。
- セッション: 32バイトの乱数のトークンを cookie `cb_session`(HttpOnly、SameSite=Strict、Path=/)で渡し、DB には SHA-256 だけ持つ。8時間で切れる。ログアウトで消す。
- 権限(サーバーが判定する。画面の表示は補助):

| 操作 | viewer | staff | lead | admin |
|---|---|---|---|---|
| 台帳を見る・検索・集計・書き出し | ○ | ○ | ○ | ○ |
| 案件を作る | × | ○(担当は自分) | ○ | ○ |
| 案件を直す | × | 自分が担当の案件だけ。担当は変えられない | ○ | ○ |
| 状態を進める | × | 自分の案件 | ○ | ○ |
| 状態を戻す(理由が要る) | × | × | ○ | ○ |
| 保留を直す・捨てる | × | × | ○ | ○ |
| 利用者の管理 | × | × | × | ○ |
| 案件を消す | 無し(消さない。状態を終わりにする) | | | |

## §6 案件の変更と同時更新

- 変更の要求は、直す項目と値に加え、画面で開いたときの `version` を必ず持つ。
- 保存は `UPDATE cases SET … , version = version + 1 WHERE case_no = ? AND version = ?`。1行も変わらなければ、先にだれかが保存している。HTTP 409 で断り、開いたときの版から今までに変わった項目(項目名・相手の値・変えた人・時刻)を audit から返す。画面は「先に◯◯さんが直しました」と、相手の値と自分の入れた値を並べて見せ、自分の入力は消さない。
- 値の検査は取り込みと同じ正規化(§4.3)を使う。
- 状態の変更は §7。状態と他の項目を同じ保存で変えてよい。
- 変わった項目ごとに audit に `update`(field・before・after)。値が同じ項目は残さない。

## §7 状態の遷移

- `transitions` にある遷移だけ。`back_transitions` は lead 以上が、理由(1〜200字)を書いたときだけ。理由は audit の note に残す。
- 状態が変わったら `status_changed_on` をその日にする。
- 終わりの状態から進む遷移は、設定に書いたときだけ。

## §8 朝の一覧と知らせる文

`case-board morning --data <フォルダ> --today YYYY-MM-DD`(`--today` を省くとローカルの今日。どの日で計算したかを最初の行に出す)。画面の「今日の確認」も同じ計算。

- 対象は終わりの状態でない案件。
- 期限切れ: 期限 < 基準日。期限間近: 基準日 ≤ 期限 ≤ 基準日+approach_days。止まったまま: 基準日 − status_changed_on ≥ stale_days。1件が複数に当たれば、すべてに載せる。
- 期限が空の案件は、期限の判定から外す(止まったままの判定はする)。
- 担当ごとに並べる(担当のログイン名の順、中は期限の早い順、同じなら案件番号順)。
- 知らせる文の下書きを `outbox/<基準日>/<ログイン名>.txt` に書く。宛先は書かない(送るのは人)。同じ基準日で作りなおすと、同じ名前に上書きする(重複しない)。中身は案件番号・案件の名前(設定で `title = true` の項目)・期限・何日過ぎたか・状態。
- **送らない。** メール・チャットに送る機能は無い。

## §9 集計

- 状態別・担当別・月別(`summary.month_field`)の、件数と金額の合計。金額が空の案件は件数にだけ数える。月が空の案件は「月なし」にまとめる。
- 画面と `case-board summary` と Excel の書き出しで、同じ関数を使う。

## §10 Excel の書き出し(帳票)

`case-board export --data <フォルダ> [--out <ファイル>]` と画面のボタン。シートは「案件一覧」「集計」「出力の情報」(作った日時・作った人・件数・金額の合計)。

- 文字の値は、セルの型を文字列に固定して書く(`=` `+` `-` `@` で始まっても数式にしない)。金額は整数の数値。
- 一時ファイルに書いて、名前を変える。前の書き出しを上書きしない(名前に日時を入れる)。

## §11 控えと戻し

- `case-board backup --data <フォルダ> --out <ファイル>`: SQLite の backup API で、使っている最中でも一貫した控えを作る。設定も一緒に(zip)。
- `case-board restore <控え> --data <空のフォルダ>`: 空のフォルダにだけ戻す(上書きしない)。戻したあと、件数・金額の合計・記録の件数を出す。

## §12 画面(Web)

- `case-board serve --data <フォルダ> [--port 8720]`。既定は 127.0.0.1 だけで待つ。社内のほかの PC から使うときは `--host <この PC の社内のアドレス>` を明示する。そのとき、起動の画面に「社内のネットワークだけで使う。インターネットに公開しない」と出す。
- 入口の検査(すべての要求):
  - Host が 127.0.0.1 / localhost / `--host` で渡した名前(とポート)以外なら 403。
  - GET/HEAD 以外は、画面が付ける独自ヘッダー `X-Case-Board: 1` と、セッションの CSRF の値(ヘッダー `X-CSRF`)を求める。Origin が付いていれば自分と一致すること。
  - ログインの画面と静的ファイル以外は、セッションが要る。
  - 返す見出し: CSP(`default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'`)、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`、API は `Cache-Control: no-store`。
- 要求の本文は 1MB まで。JSON だけ受ける。
- 画面: ログイン、台帳(一覧・検索・絞り込み・並べ替え・ページ送り)、案件の詳細と編集(版の競合の表示)、新しい案件、今日の確認(§8)、集計(§9)、保留、記録(案件ごと)、利用者(管理者)。
- 画面の文字は `textContent` / `value` で入れる。`innerHTML` を使わない。インラインの script・style を書かない。
- 待つ操作(保存・書き出し)には、待っている表示と、失敗したときのやり直しを出す。
- 色と書体は案外。のブランドの決まりに合わせる(生成り・墨黒・セージ、赤は1か所の強調だけ)。

## §13 処理の記録とエラー

- `logs/case-board.log` と端末に出すのは、時刻・利用者のログイン名・操作の種類・案件番号・件数・結果だけ。案件名・客先名・金額・メモ・パスワードを出さない。
- 思わぬ失敗は、種類の名前だけを記録し、画面には「思わぬ失敗が起きました。もう一度試してください」。
- 利用者に出すエラーは日本語で「何が・どこで・どう直すか」。

## §14 見本

- `sample-data/config/board.toml`: 架空の会社「サンプル設備工事(架空)」の案件台帳の設定。
- `sample-data/cases.xlsx`: 取り込みの見本(壊れた行を含む)。`sample-data/truth.json`: その正解(取り込みの件数・保留の行と理由の種類・集計)。**正解はツールを動かした結果から作らない。** `tools/make_dev_data.py` が「仕込みの表」から Excel と正解の両方を作る。
- `sample-data/second/`: 2つめの業種の見本(設定と Excel と正解)。`src/` を変えずに、設定だけで動くことを確かめる。
- `case-board demo --data <フォルダ>`: 見本の設定・利用者(パスワードは画面に1回だけ出す乱数)・見本の取り込みをまとめて行う。
