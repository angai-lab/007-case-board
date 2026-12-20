# テスト結果: case-board

実施日: 2026-12-19 / 環境: macOS 27.2(Apple M3)、Python 3.15.0(作業の場所)と Python 3.12.15(空のフォルダからの通し)/ 実施: Claude Code
データは、すべて架空です。**実行していないものは、「未実施」「未確認」と書いています。**

## 1. 自動テスト

```sh
.venv/bin/pip install pytest
.venv/bin/python -m pytest -q
```

結果: **202 件 通過**(`202 passed in 29.04s`。Python 3.15.0。§6 の見出しの照合の直しのあと)。空のフォルダからの通し(§5)は直す前に行い、Python 3.12.15 で `195 passed in 27.79s`(直したあとの空のフォルダからの通しは**未実施**)。

| ファイル | 件数 | 見ているもの |
|---|---|---|
| `test_normalize.py` | 94 | 金額・日付・年月・文字・選択肢・担当の読み方。読めない書き方。上限(1兆円)、カンマの位置、令和の始まり |
| `test_web.py` | 26 | 画面の入口(Host・独自ヘッダー・CSRF・Origin・本文)、返す見出し、権限、同時更新の 409、記録とログ、要求の細工、ポートが使用中のときの文 |
| `test_import.py` | 27 | 取り込み・保留・突き合わせ・取り込みなおし、壊れたファイル、見出しの探し方、値の無い数式、見出しの照合(見つからない列・当たらない見出し、金額・期限・月別の列が無いと止める) |
| `test_cases.py` | 20 | 権限、同時更新、状態の遷移、記録(直せない・消せない・入れなおせない)、検索、巨大な数 |
| `test_config_cli.py` | 14 | 壊れた設定の文、コマンドの通し、思わぬ失敗の文、demo(見本の探し方・`--sample`) |
| `test_auth.py` | 6 | パスワードの保存、セッション、締め出し、利用者の停止 |
| `test_backup_logs.py` | 6 | 控えと戻し、壊れた控え、ログに中身が出ないこと、古い控えへのトリガー |
| `test_reports.py` | 5 | 朝の一覧の境目、基準日だけで計算、下書き、集計、書き出し |
| `test_lint.py` | 2 | `src/` に業務の言葉が無いこと。2つめの業種が設定だけで動くこと |
| `test_truth.py` | 2 | 別に作った正解との突き合わせ(2業種。下の §3) |

画面のテストは、この PC の中(`127.0.0.1`)の空いたポートにサーバーを立て、`http.client` で叩きます。人がブラウザで操作する確認は §4。

## 2. 受入条件

| # | 条件 | 結果 | 確かめ方(自動は `ファイル::テスト名`) |
|---|---|---|---|
| C01 | 取り込み: 正しい行は入り、壊れた行は保留。行番号・列・理由が出る。途中で失敗したら台帳は前のまま | 通過 | `test_import.py::test_C01_import_splits_good_and_held_rows_with_reasons`、`::test_C01_failure_midway_leaves_ledger_unchanged`、`::test_broken_files`、`::test_formula_without_cached_value_is_held`、`test_truth.py::test_truth`(見本の保留19行の行番号と種類が正解と一致) |
| C02 | 突き合わせ: 元の Excel と台帳+保留の件数・金額が並ぶ。合わなければ確定しない | 通過 | `test_import.py::test_C02_reconciliation_counts_and_amounts`、`::test_C02_mismatch_aborts_and_inserts_nothing`、`::test_report_counts_rows_with_unreadable_amount`、`::test_cli_prints_unreadable_amount_rows`、`::test_missing_amount_due_or_month_column_aborts_with_reason`、`::test_amount_column_renamed_no_longer_reports_zero_equals_zero`、`test_truth.py::test_truth`。手動: demo の出力(§5) |
| C03 | 取り込みなおし: 件数が増えない。台帳で直した案件を古い Excel が上書きしない | 通過 | `test_import.py::test_C03_reimport_same_file_adds_nothing`、`::test_C03_old_excel_never_overwrites_edited_case`、`test_truth.py::test_truth`(差分ありの行が正解と一致)。手動: §5 で画面から直した案件が、取り込みなおしで「差分あり」になった |
| C04 | 権限: 閲覧は直せない。担当は自分の案件だけ。役割は管理者だけ。サーバーが断る | 通過 | `test_cases.py::test_C04_viewer_cannot_change_anything`、`::test_C04_staff_edits_only_own_case_and_cannot_change_owner`、`::test_C04_only_admin_manages_roles`、`test_web.py::test_web_viewer_cannot_update`、`::test_web_staff_cannot_edit_others_case`、`::test_web_users_admin_only`、`::test_web_held_list_and_lead_only_actions`、`test_import.py::test_import_requires_lead`。手動: まとめ役の `user role` が終了コード 3 で断られた(§5) |
| C05 | 同時更新: あとから保存した人は断られ、相手の変更が示される | 通過 | `test_cases.py::test_C05_concurrent_edit_is_refused_with_other_changes`、`::test_C05_two_threads_same_version_only_one_wins`、`test_web.py::test_web_two_sessions_conflict_409_with_detail`。手動: §5 で2人のログインから同じ版で保存し、2人目が 409 と相手の変更1件を受けた |
| C06 | 状態の遷移: 設定に無い遷移は断る。戻すのは、まとめ役以上が理由を書いたときだけ | 通過 | `test_cases.py::test_C06_transitions_forward_back_and_unknown`、`test_web.py::test_web_back_transition_needs_reason` |
| C07 | 記録: 作成・変更・状態・取り込み・ログインの失敗が残る。ツールからも直せない・消せない | 通過 | `test_cases.py::test_C07_audit_records_and_cannot_be_changed`、`::test_audit_cannot_be_overwritten_by_insert_or_replace`、`::test_audit_trigger_is_added_to_old_databases`、`test_backup_logs.py::test_restored_old_backup_gets_audit_overwrite_trigger`、`test_auth.py::test_C13_lockout_after_five_failures`(失敗の記録) |
| C08 | 期限の一覧: 基準日だけで、期限切れ・間近・止まったままを担当ごとに出す | 通過 | `test_reports.py::test_C08_morning_boundaries`、`::test_C08_uses_only_the_given_date`、`test_truth.py::test_truth`(基準日3つ。止まったままの境目 13日目・14日目) |
| C09 | 知らせる文: 下書きをファイルに作る。送らない。作りなおしても重複しない | 通過 | `test_reports.py::test_C09_outbox_drafts_overwrite_without_duplicates`、`test_web.py::test_web_morning_outbox_summary_export`。送る機能が無いことは、コードに送信の部品が無いことで確かめた(`src/` に `smtplib` 等の読みこみなし) |
| C10 | 集計: 状態別・担当別・月別の件数と金額が、別に作った正解と一致 | 通過 | `test_reports.py::test_C10_summary_matches_hand_counted_truth`、`test_truth.py::test_truth`(2業種) |
| C11 | 帳票: Excel に書き出す。= + - @ で始まる値は数式にならない。一時ファイルから名前を変える | 通過 | `test_reports.py::test_C11_export_keeps_text_as_text_and_never_overwrites`。見本の30行目の `=` で始まる案件名で確かめた |
| C12 | 控えと戻し: 戻すと、件数・金額・記録が同じ | 通過 | `test_backup_logs.py::test_C12_backup_then_restore_has_same_counts`、`::test_restore_refuses_broken_archives`、`::test_max_amounts_sum_in_summary_backup_and_restore`。手動: §5 で控え(案件58・記録71)を空のフォルダに戻し、同じ数が出た |
| C13 | 入口の守り | 通過 | `test_auth.py::test_C13_password_is_stored_irreversibly`、`::test_C13_login_session_and_logout`、`::test_C13_lockout_after_five_failures`、`test_web.py::test_C13_web_*`(9本)、`::test_C13_static_files_use_textcontent_only` |
| C14 | 記録とログに、案件名・客先名・金額・メモが出ない | 通過 | `test_backup_logs.py::test_C14_logs_have_no_case_content`、`test_web.py::test_C14_web_logs_have_no_case_values`、`::test_web_unexpected_error_is_generic_and_logged_by_type`、`test_config_cli.py::test_cli_unexpected_error_shows_generic_message`、`test_backup_logs.py::test_password_typed_as_login_name_is_not_recorded` |
| C15 | 業務の言葉がプログラムに無い。設定を替えると別の業種で動く | 通過 | `test_lint.py::test_C15_src_has_no_business_words`、`::test_C15_another_business_works_by_config_only`、`test_truth.py::test_truth[修繕の受付]`。手動: §6 の Skill の通し |
| C16 | 空のフォルダから、README の手順だけで通る | 通過(macOS) | 手動。§5。**Windows は未確認** |

## 3. 別に作った正解との突き合わせ(`tests/test_truth.py`)

見本の Excel と正解(`sample-data/truth.json`、`sample-data/second/truth.json`)は、**ツールのコードを見ない別の作り手**が、`tools/make_dev_data.py` と `tools/make_second_business.py` の「仕込みの表」から作りました。正解は、ツールを動かした結果から作っていません。仕様の読み方が割れそうな14点は、先に書き出しました(`sample-data/README.md`)。

突き合わせるもの: 取り込みの件数(全体・入る・同じ・保留)、金額の2つの合計、保留の行番号と種類、集計(合計・状態別・担当別・月別)、朝の一覧(基準日3つ。担当・種類・案件番号の組)、取り込みなおし(件数と差分ありの行)。

| 見本 | 行 | 入る | 保留 | 額の合計(読めた額) | 結果 |
|---|---|---|---|---|---|
| 設備工事(架空) | 77 | 58 | 19 | 700,102,000円 | 一致 |
| 修繕の受付(架空) | 22 | 16 | 6 | 1,825,000円 | 一致 |

**最初に突き合わせた1回目で、2業種とも一致しました。** そのあとの直し(査読の指摘)のあとも、毎回一致しています。

見本の説明(`sample-data/README.md`)の保留の表で、28行目と58行目の中身が入れ替わって書かれていました(正解とツールは、28行目=「-30000」、58行目=「約100万」で一致)。表を正解に合わせて直しました。`truth.json` は変えていません。

## 4. 手動の確認

| 確かめたこと | 結果 |
|---|---|
| 画面を見本で操作(作り手が、作りながら) | 直したこと: 保留の行が入力欄に入らない、隠したはずの「戻す理由」の欄が出る、「戻す」がはじめに選ばれる、狭い画面で列が潰れる、開いた直後に「切れました」と出る |
| 空のフォルダの一式で、画面を開く(§5) | ログインの画面、台帳の一覧(終わったものを除いて48件)、集計(58件 563,112,000円、状態別・担当別)が出た |
| 2つのログインで同じ案件を保存(§5) | 2人目は 409。「先に高橋 誠さんがこの案件を保存しました(開いたときは版 1、今は版 2)」と、相手の変更1件 |
| ポートが使用中で `serve` | 「ポート 8720 は、ほかのプログラム…が使っています。…--port 8721 のように…」(終了コード 2)。**書く途中で見つけて直した**(前は「思わぬ失敗」と出ていた) |
| 社内のアドレスでない `--host` | 「アドレス 192.0.2.10 で待ち受けられません。…」(終了コード 2) |
| **人が2つのブラウザを並べて、同時に同じ案件を直す** | **未実施**(上の2つのログインは、プログラムから) |
| スマホの幅で読めるか | 作り手が狭い幅で列が潰れるのを直した。実機のスマホでは**未確認** |
| Windows・Linux での起動 | **未確認** |

## 5. 空のフォルダからの通し(C16)

`sh tools/export_public.sh <空のフォルダ>` で渡す一式を切り出し、そのフォルダで README の手順を上から打ちました。

| 手順 | 打ったもの | 結果 |
|---|---|---|
| 版を確かめる | `python3 --version` | `Python 3.9.6`(macOS に最初から入っているもの)。README の「困ったとき」どおり、Homebrew の 3.12 を使う |
| 作る・入れる | `python3.12 -m venv .venv`、`.venv/bin/pip install -e .` | 入った(case-board 0.1.0、openpyxl 3.1.5、defusedxml 0.7.1) |
| 見本 | `.venv/bin/case-board demo --data work/demo` | 利用者6人。`件数: Excel 77 = 新しく 58 + 台帳と同じ 0 + 保留 19 → 合う`、`額の合計(円): Excel 700,102,000 / 突き合わせ 700,102,000 → 合う` |
| 画面 | `.venv/bin/case-board serve --data work/demo` → http://127.0.0.1:8720 | §4 のとおり。検索・集計・今日の確認・書き出し・保留(19件)・同時更新の 409 も、画面と同じ要求で確かめた |
| 利用者 | `user add`、`user role`、まとめ役からの `user role` | 足した・変えた・断られた(終了コード 3) |
| 取り込みなおし | `import sample-data/cases_reimport.xlsx --as tanaka` | 確かめるだけ。`新しく 0 + 台帳と同じ 55 + 保留 22`。差分ありは 18・76・79行目(18行目は、画面でメモを直した案件。古い Excel が上書きしない) |
| 朝の一覧 | `morning --today 2027-01-15` | `過ぎた 14件 / 近い 4件 / 止まったまま 48件`、下書き4件 |
| 集計・書き出し | `summary`、`export` | `合計: 58件 563,112,000円`。`exports/case-board-…xlsx` |
| 控えと戻し | `backup --out work/demo-backup.zip`、`restore … --data work/restored` | 案件 58件 / 記録 71件 / 額の合計 563,112,000円 が同じ |
| テスト | `.venv/bin/pip install pytest`、`.venv/bin/python -m pytest -q` | `195 passed in 27.79s` |

書く途中で見つけて直したこと:

- `pip install .`(`-e` なし)で入れると、`demo` が見本を見つけられなかった(見本をパッケージの2つ上で探していたため)。今のフォルダの `sample-data/` も探し、`--sample <フォルダ>` でも渡せるようにした。テストを2本足した。切り出した一式で `pip install .` の環境を別に作り、ツールのフォルダからの `demo` と、別のフォルダからの `demo --sample` が通ること、見つからないときの文に `--sample` が出ることを確かめた。画面のファイル(`static/`)も入っていた。
- README の手順は、`-e` を付けるやり方を本筋にし、付けないときの直し方を「困ったとき」に書いた。

## 6. 設定の Skill の通し(`skill/case-board-setup/`)

2つめの見本(架空の「修繕の受付」)を、**新しい会社の Excel のつもりで**、Skill の手順どおりに通しました。見本の `sample-data/second/board.toml` は写さず、Excel の見出しの行と「聞き取りの答え」から設定を書きました。

| 手順 | したこと | 結果 |
|---|---|---|
| 2. 設定を書く | 見出し・型・状態・遷移・期限の日数(間近2日・止まったまま7日)を書く。金額の列は `label = "概算"` と書いた(Excel の見出しは「概算金額」) | |
| 3. 確かめの取り込み(1回目) | `init --config`、`user add` 4人、`import`(`--commit` なし) | 22行 = 入る17 + 保留5。**金額の合計が 0 で「合う」** |
| 見出しを確かめる | `check_headers.py`(この時点の手順。のちに、確かめるだけの取り込みが列を照らすようにしたので、このスクリプトは外した) | 「概算金額 → どの項目にも当たらない」。`aliases = ["概算金額"]` を足した |
| 4. 保留を読む | 担当「山本」が未登録 | 使う人として `user add` |
| 3. 確かめの取り込み(2回目) | `import`(`--commit` なし) | 22行 = 入る17 + 保留5、額の合計 1,825,000円(読めない額1行)。保留は、番号の重なり2・設定に無い状態「保留中」・年の無い日付・「約3万」で、どれも「データで直す」もの |
| 5. 突き合わせ | 件数22行、額の合計を正解(`second/truth.json` の 1,825,000円)と比べる | 一致。入る行は正解の16行+「山本」の行1行 = 17行、集計 17件 1,585,000円(正解 16件 1,425,000円 + 160,000円) |
| 6. 入れる | `import --commit`、`summary` | 入った |
| 7. 画面 | `serve` し、まとめ役で、保留を画面と同じ要求で片づけた(4行を直して入れ、重なりの1行を理由つきで捨てた) | 保留0。集計 21件 1,780,000円。`morning --today 2027-02-10`(過ぎた8・近い3・止まったまま19)、`export` も通った |
| 直したあとの確かめ | 下の「見つけたこと」をツールで直したあと、1回目と同じ設定(`aliases = ["概算金額"]` なし)と利用者5人で `import --commit` | 「見つからない列: 『概算』(止める)」「当たらない見出し: G列『概算金額』」と直し方が件数より先に出て、`止めました。台帳に何も入れていません。`(終了コード 1)。台帳は0件のまま |

見つけたこと: **必須でない列の見出しが設定に当たらないと、その列は黙って読み飛ばされ、金額の合計が 0 のまま「合う」と出る。** ツールの突き合わせは、読めた額の中での一致しか見ないためです。はじめは Skill に見出しを確かめるスクリプトを足して手当てしましたが、ツールの誤りとして直しました。取り込みの報告と CLI に「見つからない列」と「当たらない見出し」(列の記号つき)を件数より先に出し、金額・期限・月別の集計に使う列が見つからないときは、`--commit` でも止めて何も入れません(仕様 §4.2)。ほかの必須でない列は知らせるだけです。再現のテストを7本足しました(`test_import.py` の見出しの照合)。

Skill の聞き取りは、人の答えを Claude Code が演じて進めました。本物の利用者との聞き取りは**未実施**です。パスワードは、テストのために作った値を標準入力から渡しました(Skill の手順では、人が端末で打ちます)。

## 7. 別の読み手による査読

別に起動した読み手が、壊しにいく査読をしました。重い指摘なし。中2件・低6件を直し、再現のテストを足しました(内容は [security-review.md](security-review.md) の §4)。破れなかったもの: 権限、同時更新(12本同時に保存して1本だけ通る)、書き出しの数式化、控えの zip slip。

## 8. 性能

計測: 2026-12-19、この Mac(Apple M3)、Python 3.15.0。詳しくは [cost-benefit.md](cost-benefit.md)。

| 計ったもの | 見本 77行 | 架空の 5,000行(計測のために作った) |
|---|---|---|
| 取り込み(入れる) | 16 ミリ秒 | 0.69 秒 |
| 集計 | 3 ミリ秒 | 28 ミリ秒 |
| 朝の一覧 | 2 ミリ秒 | 24 ミリ秒 |
| 書き出し | 36 ミリ秒 | 0.44 秒 |
| 一覧の検索(1ページ目) | 1 ミリ秒 | 38 ミリ秒 |

処理の中だけの時間(Python の起動を含まない)。5,000行を超える量、20人が同時に使うときの応答は、**測っていません。**

## 9. 未確認のこと・知っている制約

- **Windows・Linux では確かめていません。**
- **人が2つのブラウザを並べて同時に直す確認は、していません**(2つのログインからの同時保存は、プログラムで確かめた)。
- **細工した Excel(XML 爆弾・XXE)の実物は、流していません。** defusedxml が有効なこと、大きさの上限、壊れた xlsx は、テストしています。
- 5,000行を超える量、20人が同時に使う負荷は、測っていません。
- 実機のスマホでの表示は、確かめていません。
- 必須でない列(金額・期限・月別の集計の列を除く)の見出しが当たらないと、その列は空のまま取り込みます。止めずに、報告と CLI に「見つからない列」「当たらない見出し」として出します(§6)。
- `--host` で社内に開くと、通信は暗号化されません(TLS なし)。[security-review.md](security-review.md) の §5。

### 列の照合を足したあとの C16(2026-12-19、Claude Code が実行)

`tools/export_public.sh` で空のフォルダへ切り出し、Python 3.12 の新しい仮想環境に `pip install -e ".[dev]"` → `case-board demo --data work/demo` → `pytest -q`。demo は「見つからない列: なし / 当たらない見出し: なし」、件数 77 = 58 + 0 + 19・額 700,102,000 で「合う」。テストは `202 passed`。
