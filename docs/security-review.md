# セキュリティレビュー: case-board

実施日: 2026-12-19 / 対象: 渡す一式(`src/` `tests/` `skill/` `sample-data/` `tools/` `docs/` README)
見たのは Claude Code と、役を分けて別に起動した Claude Code(壊しにいく査読)です。専門の第三者による監査は、していません。

## 1. 前提

- 社内の1台の PC(またはサーバー)で動かし、社内の数人〜20人がブラウザで使う。
- インターネットには出さない。外部のサービス・AI にはつながない。
- 守りたいもの: 案件の中身(客先・金額・メモ)、変更の記録、利用者のパスワード。

## 2. このツールが触るもの

| もの | 読む | 書く |
|---|---|---|
| `--data` のフォルダの `board.toml`(設定) | ○ | ×(`init` が1回写すだけ) |
| `board.db`(台帳・利用者・記録・保留・セッション) | ○ | ○ |
| 取り込む Excel | ○ | ×(元のファイルを書きかえない) |
| `imports/`(取り込みの報告)、`outbox/`(知らせる文の下書き)、`exports/`(書き出し)、`logs/` | ○ | ○ |
| ネットワーク | 待ち受けだけ(既定 `127.0.0.1`) | 外へは出ない |
| ほかのプログラムの実行 | × | × |

## 3. 脅威と守り

| 脅威 | 守り | 確かめ方 |
|---|---|---|
| 社内のほかの PC・外から画面に入られる | 待ち受けの既定は `127.0.0.1`。ほかの PC から使うのは `--host` を明示したときだけで、起動のときに「社内のネットワークだけで使う。インターネットに公開しない」と出す | `test_C13_web_lan_host_only_when_given`、手動(起動の表示) |
| 別の名前で来た要求(DNS の付け替え) | Host が `127.0.0.1` / `localhost` / `--host` の名前とポート以外なら 403 | `test_C13_web_wrong_host_is_403` |
| 別のサイトのページから書き込ませる(CSRF) | GET/HEAD 以外は、独自ヘッダー `X-Case-Board: 1` と、セッションごとの CSRF の値(`X-CSRF`)を求める。Origin があれば自分と一致すること。本文は JSON(`application/json`)だけ。cookie は `SameSite=Strict` | `test_C13_web_write_needs_custom_header`、`test_C13_web_csrf_required`、`test_C13_web_foreign_origin_is_403`、`test_C13_web_body_json_only_and_size` |
| ログインせずに見る | ログインの画面と静的ファイル以外は、セッションが要る(401) | `test_C13_web_no_session_is_401` |
| セッションの盗み・使い回し | 32バイトの乱数のトークンを `HttpOnly`・`SameSite=Strict` の cookie で渡す。DB には SHA-256 だけを持つ。8時間で切れる。ログアウト・利用者の停止・パスワードの再設定で消す | `test_C13_login_session_and_logout`、`test_disable_and_reset_password_end_sessions` |
| パスワードの漏れ | `hashlib.scrypt`(n=2^14, r=8, p=1, 塩16バイト)で保存。比べるのは `hmac.compare_digest`。12文字以上。記録・画面・ログに出さない。demo のパスワードは乱数で、画面に1回だけ出す | `test_C13_password_is_stored_irreversibly` |
| パスワードの総当たり | 5回続けて間違えたら15分断る。断っている間は正しいパスワードでも断る。いない利用者・止めた利用者も同じ文で断る(名前を探らせない) | `test_C13_lockout_after_five_failures`、`test_unknown_and_disabled_users_get_same_message`、`test_C13_web_login_success_fail_lockout` |
| ログイン名の欄に打ったパスワードが記録に残る | ログイン名の決まりに合わない名前は、記録とログに `-` と残す | `test_password_typed_as_login_name_is_not_recorded` |
| 役割を越えた操作 | 権限はサーバー(`Board`)が判定する。画面で隠すのは補助。画面とコマンドは同じ判定を通る | `test_C04_*`、`test_web_viewer_cannot_update`、`test_web_staff_cannot_edit_others_case`、`test_web_users_admin_only`、`test_web_held_list_and_lead_only_actions` |
| 同時に直して、黙って上書き | 保存は `version` を照らす `UPDATE … WHERE version = ?`。1行も変わらなければ 409 で断り、開いた版から後の変更を返す | `test_C05_concurrent_edit_is_refused_with_other_changes`、`test_C05_two_threads_same_version_only_one_wins`、`test_web_two_sessions_conflict_409_with_detail`。査読で12本同時に保存して1本だけ通ることを確かめた |
| 変更の記録の書き換え・消去 | `audit` に、UPDATE と DELETE を断るトリガー。すでにある番号への INSERT(`INSERT OR REPLACE` を含む)も BEFORE INSERT のトリガーで断る。トリガーは台帳を開くたびに足す(古い台帳・戻した控えにも効く) | `test_C07_audit_records_and_cannot_be_changed`、`test_audit_cannot_be_overwritten_by_insert_or_replace`、`test_audit_trigger_is_added_to_old_databases`、`test_restored_old_backup_gets_audit_overwrite_trigger` |
| 古い Excel で台帳を上書き | 取り込みは既定で確かめるだけ。台帳と値が違う行は上書きせず「差分あり」の保留。件数・金額の突き合わせが合わなければ何も入れない。1つのトランザクションで入れ、途中で失敗したら戻す | `test_C03_*`、`test_C02_mismatch_aborts_and_inserts_nothing`、`test_C01_failure_midway_leaves_ledger_unchanged` |
| 細工された Excel(XML の巨大展開・外部実体) | defusedxml を入れ、openpyxl がそれを使う。開く前に大きさ(20MB)と拡張子を見て、zip の展開後の合計(300MB)を見る。行は10万行まで。壊れた xlsx は日本語の1行で断る | `test_broken_files`、`test_wrong_extension_and_too_large`。**XML 爆弾・XXE の実物は流していない**(下の「残る危険」) |
| 書き出した Excel を開いたときの数式の実行(CSV/数式注入) | 文字の値はセルの型を文字列に固定して書く。`=` `+` `-` `@` で始まっても数式にしない。書き出しは一時ファイルから名前を変え、前の書き出しを上書きしない | `test_C11_export_keeps_text_as_text_and_never_overwrites`。見本の30行目に `=` で始まる案件名を仕込んだ |
| 画面への文字の差し込み(XSS) | 画面の文字は `textContent` / `value` で入れる。`innerHTML`・インラインの script・style を使わない。CSP `default-src 'self'; script-src 'self'; …; frame-ancestors 'none'`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`、API は `Cache-Control: no-store` | `test_C13_static_files_use_textcontent_only`、`test_C13_web_security_headers` |
| 静的ファイルの道でフォルダの外を読む | 配るファイルは名前で決め打ち(3つ)。パスを組み立てない | コードの読み取り |
| 要求の細工(大きな本文、Content-Length の細工、GET の本文の持ち越し) | 本文は1MBまで。Content-Length は数字だけ。GET の本文は読み捨てて、次の要求として読まない | `test_C13_web_body_json_only_and_size`、`test_web_content_length_must_be_plain_digits`、`test_web_get_with_body_does_not_smuggle_next_request` |
| 巨大な数で止める(整数のあふれ) | 金額は1兆円まで。版・URL の整数も上限を見る。超えれば 400(取り込みでは保留) | `test_huge_amount_is_refused_not_crashed`、`test_huge_version_is_refused_not_crashed`、`test_web_huge_amount_is_400_not_500`、`test_max_amounts_sum_in_summary_backup_and_restore` |
| ログ・画面のエラーから中身が漏れる | ログと端末に出すのは、時刻・ログイン名・操作の種類・案件番号・件数・結果だけ。思わぬ失敗は種類の名前だけを残し、画面には決まった文 | `test_C14_logs_have_no_case_content`、`test_C14_web_logs_have_no_case_values`、`test_web_unexpected_error_is_generic_and_logged_by_type`、`test_cli_unexpected_error_shows_generic_message` |
| 控えから戻すときに、外へ書かせる(zip slip)・今の台帳を消す | 控えの中の名前(パス)を使わず、決まった名前にだけ書く。中身の大きさを見る。空のフォルダにだけ戻す | `test_restore_refuses_broken_archives`、`test_C12_backup_then_restore_has_same_counts`。査読で zip slip を試し、破れなかった |
| 秘密・実データの混入 | 見本はすべて架空(会社・人・客先)。パスワードは見本のファイルに書かない。`work/` `data/` `*.db` は `.gitignore` | 一式を語で探した |

## 4. 査読で見つかったことと、したこと

別に起動した読み手が、壊しにいく査読をしました。重い指摘はありませんでした。

| 重さ | 指摘 | したこと |
|---|---|---|
| 中 | `INSERT OR REPLACE` で記録を書き換えられる(トリガーが UPDATE・DELETE だけだった) | BEFORE INSERT のトリガーを足した。古い台帳・控えにも開くときに足す |
| 中 | 巨大な額で 500。集計と控えが整数のあふれで止まる | 金額の上限(1兆円)。版・URL の整数の上限 |
| 低 | 突き合わせが、仕組み上ずれない(読めなかった額は両側から外れる) | 「額が書いてあるのに読めなかった行」の数を、報告とコマンドに出す |
| 低 | 「1,2,3」を 123 と読む。令和元年5月より前を受ける | 3桁ごとの正しいカンマだけ受ける。令和は2019年5月1日から |
| 低 | JSON の一覧・入れ子を文字にして保存 | 400 で断る |
| 低 | Content-Length「2_9」を受ける。GET の本文を次の要求として読む | 数字だけ受ける。GET の本文は読み捨てる |
| 低 | ログイン名の欄に打ったパスワードが記録に残る | 決まりに合わない名前は `-` と残す |
| 低 | 案件番号の大文字・小文字 | 変えず、決めごととして仕様に書いた(番号の付け方は会社ごとに違うため) |

破れなかったもの: 権限、同時更新、書き出しの数式化、控えの zip slip。

## 5. 残る危険(使う人に伝えること)

- **社内に開くと、通信は暗号化されません(TLS なし)。** `--host` で社内に開くと、同じネットワークの中で通信を覗ける人には、パスワードと案件の中身が見えます。信頼できる社内のネットワーク(来客用の Wi-Fi でない所)だけで使ってください。インターネットに公開してはいけません。暗号化が要るなら、社内の決まりに沿って、前に TLS を受け持つ仕組みを置くことになります(このツールには入っていません。確かめてもいません)。
- **PC そのものに入れる人は、何でもできます。** `board.db` は SQLite のファイルです。PC に入れる人は、別のプログラム(sqlite3 など)でトリガーを外して記録を書き換えられます。記録が消せないのは「ツールからは」です。データのフォルダは、使う人だけが読めるようにしてください。
- **控えのファイルには、すべてが入っています。** 案件の中身と、パスワードのハッシュです。社外に持ち出さないでください。
- **ログインの失敗で、他人を締め出せます。** 5回間違えると、その利用者は15分入れません。わざと間違えれば、他人を締め出せます。社内の数人〜20人で使う前提で、こちらを選びました。
- **XML 爆弾・XXE の実物は流していません。** defusedxml が有効なことと、大きさの上限はテストしていますが、細工した Excel そのものを読ませる試しは、していません。
- **Windows では確かめていません。** ファイルの名前の変え方(一時ファイル → 名前を変える)や、パスの扱いが違う恐れがあります。
- 画面には、パスワードの強さを測る仕組み・二要素認証はありません。12文字以上だけを求めます。
- 依存は openpyxl と defusedxml の2つ(版の範囲を `pyproject.toml` で決めています)。脆弱性の自動の見張りは、入っていません。入れたあとも、ときどき更新してください。
