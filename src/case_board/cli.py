import argparse
import datetime as dt
import getpass
import secrets
import sys
from pathlib import Path

from . import __version__, logs
from .board import CLI_READER, ROLES, Board
from .errors import BoardError
from .importer import HEADER_FIX

PROJECT_DIR = Path(__file__).resolve().parents[2]
SAMPLE_CONFIG = PROJECT_DIR / "sample-data" / "config" / "board.toml"
SAMPLE_XLSX = PROJECT_DIR / "sample-data" / "cases.xlsx"
SAMPLE_USERS = PROJECT_DIR / "sample-data" / "users.toml"


def _password(from_stdin: bool, who: str) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    a = getpass.getpass(f"{who} のパスワード(12文字以上): ")
    b = getpass.getpass("もう一度: ")
    if a != b:
        raise BoardError("2回のパスワードが違います。もう一度やりなおしてください。")
    return a


def _date(s: str) -> dt.date:
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"基準日 {s!r} は YYYY-MM-DD で書いてください(例: 2026-01-05)。") from None


def _print_import(r: dict) -> None:
    print(f"取り込み {r['import_id']}: {r['file_name']}(見出しは{r['header_row']}行目)")
    # 見出しの照合を件数より先に出す。当たらない列があると、件数・額が合っていても中身が空のことがあるため。
    # 何も無くても「なし」と出し、確かめたことを見せる
    miss = r["missing_fields"]
    print("  見つからない列: " + ("なし" if not miss else
          "、".join(f"『{m['label']}』{'(止める)' if m['blocking'] else ''}" for m in miss)))
    print("  当たらない見出し: " + ("なし" if not r["unmatched_headers"] else
          "、".join(f"{u['column']}列『{u['header']}』" for u in r["unmatched_headers"])))
    if miss or r["unmatched_headers"]:
        print(f"  {HEADER_FIX}")
    print(f"  件数: Excel {r['rows_total']} = 新しく {r['inserted']} + 台帳と同じ {r['same']} + 保留 {r['held']}"
          f"  → {'合う' if r['rows_ok'] else '合わない'}")
    print(f"  額の合計(円): Excel {r['amount_excel']:,} / 突き合わせ {r['amount_checked']:,}"
          f"  → {'合う' if r['amount_ok'] else '合わない'}")
    # 読めなかった額は突き合わせの両側から外れるので、合計が合っていても見落としがありうる。0行でも出して見せる
    print(f"  額が書いてあるのに読めなかった行: {r['amount_unreadable_rows']}行(合計に入っていません。保留を確かめてください)")
    for h in r["held_rows"]:
        print(f"  保留 {h['row_no']}行目({h['kind']})")
    msg = {"dry_run": "確かめただけです。台帳に入れるときは --commit を付けます。",
           "committed": "台帳に入れました。保留の行は、画面の「保留」で直すか捨てます。",
           "aborted": "止めました。台帳に何も入れていません。"}
    print(msg[r["status"]])
    if r["abort_reason"]:
        print(f"止めた理由: {r['abort_reason']}")
    print(f"報告: {r['report_md']}")


def _print_summary(s: dict, b: Board) -> None:
    c = b.cfg
    print(f"合計: {s['total']['count']}件 {s['total']['amount']:,}円")
    blocks = [(c.status_field.label, s["by_status"], None), (c.owner_field.label, s["by_owner"], "display_name")]
    if c.month_field:
        blocks.append((c.get_field(c.month_field).label, s["by_month"], None))
    for title, rows, lab in blocks:
        print(f"\n[{title}別]")
        for e in rows:
            name = (e.get(lab) if lab else None) or e["key"] or "(空)"
            print(f"  {name}\t{e['count']}件\t{e['amount']:,}円")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="case-board", description="Excel の案件の管理表を、みんなで使う台帳にする。")
    p.add_argument("--version", action="version", version=f"case-board {__version__}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data", required=True, help="データのフォルダ")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("init", parents=[common], help="データのフォルダを作り、最初の管理者を作る")
    sp.add_argument("--admin", required=True, help="管理者のログイン名")
    sp.add_argument("--name", default="管理者", help="管理者の表示名")
    sp.add_argument("--config", help="設定のファイル(省くと見本の設定をコピーする)")
    sp.add_argument("--password-stdin", action="store_true", help="パスワードを標準入力の1行目から読む(テスト用)")

    up = sub.add_parser("user", help="利用者の管理(管理者)").add_subparsers(dest="ucmd", required=True)
    for name, doc in (("add", "利用者を足す"), ("role", "役割を変える"), ("disable", "止める"),
                      ("reset-password", "パスワードを再設定する")):
        s = up.add_parser(name, parents=[common], help=doc)
        s.add_argument("--as", dest="actor", required=True, help="操作する管理者のログイン名")
        s.add_argument("--login", required=True)
        if name == "add":
            s.add_argument("--name", required=True, help="表示名")
        if name in ("add", "role"):
            s.add_argument("--role", required=True, choices=ROLES)
        if name in ("add", "reset-password"):
            s.add_argument("--password-stdin", action="store_true")

    sp = sub.add_parser("import", parents=[common], help="Excel を取り込む(既定は確かめるだけ)")
    sp.add_argument("xlsx")
    sp.add_argument("--as", dest="actor", required=True, help="取り込む人のログイン名(まとめ役以上)")
    sp.add_argument("--commit", action="store_true", help="台帳に入れる")

    sp = sub.add_parser("morning", parents=[common], help="朝の一覧と、知らせる文の下書き")
    sp.add_argument("--today", type=_date, help="基準日 YYYY-MM-DD(省くと今日)")
    sub.add_parser("summary", parents=[common], help="集計")
    sp = sub.add_parser("export", parents=[common], help="案件一覧と集計を Excel に書き出す")
    sp.add_argument("--out")
    sp = sub.add_parser("backup", parents=[common], help="控えを作る")
    sp.add_argument("--out", required=True)
    sp = sub.add_parser("restore", parents=[common], help="控えを空のフォルダに戻す")
    sp.add_argument("archive")
    sp = sub.add_parser("demo", parents=[common], help="見本の設定・利用者・取り込みをまとめて行う")
    sp.add_argument("--sample", help="見本のフォルダ(config/board.toml・users.toml・cases.xlsx がある所。省くと自動で探す)")
    sp = sub.add_parser("serve", parents=[common], help="画面を開く(既定は この PC の中だけ 127.0.0.1)")
    sp.add_argument("--port", type=int, default=8720)
    sp.add_argument("--host", help="社内のほかの PC から使うときの、この PC の社内のアドレス")

    args = p.parse_args(argv)
    data = Path(args.data)
    logs.attach_terminal()
    try:
        return _run(args, data)
    except BoardError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return e.exit_code
    except KeyboardInterrupt:
        print("中断しました。", file=sys.stderr)
        return 130
    except Exception as e:  # 思わぬ失敗は種類だけを残す(文には値が入りうる)
        logs.unexpected(args.cmd, e)
        print("思わぬ失敗が起きました。もう一度試してください。続くときは logs/case-board.log の時刻を添えて知らせてください。",
              file=sys.stderr)
        return 1


def _run(args, data: Path) -> int:
    if args.cmd == "init":
        cfg = Path(args.config) if args.config else SAMPLE_CONFIG
        if not cfg.is_file():
            raise BoardError(f"設定のファイル {cfg} がありません。--config で board.toml を指定してください。")
        pw = _password(args.password_stdin, args.admin)
        Board.create(data, cfg, args.admin, args.name, pw)
        print(f"作りました: {data}(管理者 {args.admin})")
        print("次: case-board user add で利用者を足し、case-board import で Excel を取り込みます。")
        return 0
    if args.cmd == "restore":
        from .backup import restore
        s = restore(Path(args.archive), data)
        print(f"戻しました: {data}")
        print(f"  案件 {s['cases']}件 / 額の合計 {s['amount']:,}円 / 記録 {s['audit']}件 / 利用者 {s['users']}人 / 保留 {s['held_open']}件")
        return 0
    if args.cmd == "demo":
        return _demo(data, Path(args.sample) if args.sample else None)

    if args.cmd == "serve":
        from .web import serve
        serve(data, args.host, args.port)
        return 0

    b = Board(data)
    if args.cmd == "user":
        actor = b.user_by_login(args.actor)
        if args.ucmd == "add":
            pw = _password(args.password_stdin, args.login)
            b.add_user(actor, args.login, args.name, args.role, pw)
            print(f"足しました: {args.login}({args.role})")
        elif args.ucmd == "role":
            b.set_role(actor, args.login, args.role)
            print(f"役割を変えました: {args.login} → {args.role}")
        elif args.ucmd == "disable":
            b.disable_user(actor, args.login)
            print(f"止めました: {args.login}(ログイン中の画面も切れます)")
        else:
            pw = _password(args.password_stdin, args.login)
            b.reset_password(actor, args.login, pw)
            print(f"パスワードを再設定しました: {args.login}")
        return 0
    if args.cmd == "import":
        r = b.run_import(b.user_by_login(args.actor), Path(args.xlsx), commit=args.commit)
        _print_import(r)
        return 0 if r["status"] != "aborted" else 1
    if args.cmd == "morning":
        today, how = (args.today, "--today で指定") if args.today else (dt.date.today(), "今日の日付")
        m = b.morning(CLI_READER, today)
        paths = b.write_outbox(CLI_READER, today)
        print(f"基準日: {m['today']}({how})")
        cnt = m["counts"]
        print(f"過ぎた {cnt['overdue']}件 / 近い {cnt['approaching']}件 / 止まったまま {cnt['stale']}件")
        for g in m["groups"]:
            print(f"\n{g['display_name'] or '(なし)'}({g['owner'] or '-'})")
            for i in g["items"]:
                print(f"  {i['case_no']}\t{i['due'] or '-'}\t{','.join(i['kinds'])}")
        print(f"\n知らせる文の下書き: {len(paths)}件 → {b.data_dir / 'outbox' / m['today']}(送るのは人です。このツールは送りません)")
        return 0
    if args.cmd == "summary":
        _print_summary(b.summary(CLI_READER), b)
        return 0
    if args.cmd == "export":
        print(f"書き出しました: {b.export_xlsx(CLI_READER, args.out)}")
        return 0
    if args.cmd == "backup":
        from .backup import backup
        s = backup(data, Path(args.out))
        print(f"控えを作りました: {args.out}(案件 {s['cases']}件 / 記録 {s['audit']}件)")
        return 0
    raise BoardError(f"知らないコマンドです: {args.cmd}")


def _sample_files(sample: Path | None) -> tuple[Path, Path, Path]:
    """見本の3つのファイルを探す。

    パッケージの2つ上(`pip install -e .` で入れたとき)を先に見て、無ければ今のフォルダの sample-data/ を見る。
    `pip install .` で入れると、パッケージは .venv の中に写され、2つ上に見本が無いため。
    """
    if sample is not None:
        return sample / "config" / "board.toml", sample / "users.toml", sample / "cases.xlsx"
    if SAMPLE_CONFIG.is_file():
        return SAMPLE_CONFIG, SAMPLE_USERS, SAMPLE_XLSX
    here = Path.cwd() / "sample-data"
    if (here / "config" / "board.toml").is_file():
        return here / "config" / "board.toml", here / "users.toml", here / "cases.xlsx"
    return SAMPLE_CONFIG, SAMPLE_USERS, SAMPLE_XLSX


def _demo(data: Path, sample: Path | None = None) -> int:
    import tomllib
    config, users_toml, xlsx = _sample_files(sample)
    missing = [p for p in (config, users_toml, xlsx) if not p.is_file()]
    if missing:
        raise BoardError("見本のファイルが見つかりません: " + "、".join(str(p) for p in missing)
                         + "。ツールのフォルダ(sample-data/ がある所)で打つか、--sample <sample-data のフォルダ> を付けてください。")
    try:
        users = tomllib.loads(users_toml.read_text(encoding="utf-8")).get("users", [])
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        raise BoardError(f"{users_toml.name} が TOML として読めません。見本を作りなおしてください。") from None
    admins = [x for x in users if x.get("role") == "admin"]
    if not admins:
        raise BoardError(f"{users_toml.name} に role = \"admin\" の利用者がいません。1人足してください。")
    first = admins[0]
    pws = {x.get("login"): secrets.token_urlsafe(12) for x in users}
    b = Board.create(data, config, first.get("login"), first.get("display_name"), pws[first.get("login")])
    admin = b.user_by_login(first.get("login"))
    for x in users:
        if x is not first:
            b.add_user(admin, x.get("login"), x.get("display_name"), x.get("role", "staff"), pws[x.get("login")])
    print("見本の利用者を作りました。パスワードはここに1回だけ出します(控えてください)。")
    for x in users:
        print(f"  {x.get('login')}\t{x.get('display_name')}\t{x.get('role')}\t{pws[x.get('login')]}")
    _print_import(b.run_import(admin, xlsx, commit=True))
    print(f"\n次: case-board serve --data {data} で画面を開きます。")
    return 0
