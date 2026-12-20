"""Excel の読み取り・行ごとの正規化・振り分け・報告(§4)。DB への書き込みは board.py が1つのトランザクションで行う。"""
import datetime as dt
import hashlib
import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config, canon
from .errors import BoardError
from .normalize import Problem, is_blank, normalize

HEADER_SEARCH_ROWS = 10
MAX_ROWS = 100_000
MAX_UNZIPPED = 300 * 1024 * 1024  # 小さな zip が展開で膨らむ細工を、開く前に断る


@dataclass
class Sheet:
    name: str
    header_row: int
    cols: dict[str, int]          # 項目の key → 列の位置(0から)
    rows: list[tuple[int, list, set[int]]]  # (Excel の行, 値の並び, 値の無い数式の列)
    # 見出しの行にあって、どの項目の label・aliases にも当たらなかった列 (列の位置, 見出しの文字)。
    # 黙って読み飛ばすと、見出しの書き違いに誰も気づかないため、報告に出す
    unmatched: list[tuple[int, str]] = field(default_factory=list)


@dataclass
class Row:
    row_no: int
    values: dict
    raw: dict
    reasons: list[str] = field(default_factory=list)
    amount: int | None = None
    key: str | None = None
    kind: str | None = None       # None / invalid / duplicate_in_file / differs / same
    # 額のセルに何か書いてあるのに読めなかった(値の無い数式を含む)。突き合わせの両側から外れて
    # 合計に表れないため、件数だけを報告に出して人に見せる(§4.5・§4.7)
    amount_unreadable: bool = False


def _col_letter(i: int) -> str:
    s, n = "", i + 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _jsonable(v):
    if v is None or isinstance(v, (str, int)) and not isinstance(v, bool):
        return v
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return str(v)  # 浮動小数は文字にして残す(額を浮動小数のまま持たない)


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_file(path: Path, max_mb: int) -> None:
    p = Path(path)
    if not p.is_file():
        raise BoardError(f"取り込むファイル {p.name} が見つかりません。ファイルの場所を確かめてください。")
    if p.suffix.lower() != ".xlsx":
        raise BoardError(f"{p.name} は .xlsx ではありません。Excel で開き「Excel ブック(.xlsx)」で保存しなおしてください。")
    size = p.stat().st_size
    if size == 0:
        raise BoardError(f"{p.name} は空のファイル(0バイト)です。Excel で保存しなおしたファイルを渡してください。")
    if size > max_mb * 1024 * 1024:
        raise BoardError(f"{p.name} は {size // (1024 * 1024)}MB あり、上限の {max_mb}MB を超えています。"
                         "行を分けるか、board.toml の [board] の max_file_mb を見直してください。")
    try:
        with zipfile.ZipFile(p) as z:
            total = sum(i.file_size for i in z.infolist())
    except (zipfile.BadZipFile, OSError):
        raise BoardError(f"{p.name} が壊れているか、xlsx の形ではありません。Excel で開けるか確かめ、保存しなおしてください。") from None
    if total > MAX_UNZIPPED:
        raise BoardError(f"{p.name} は展開すると大きすぎます。不要な行・列を消して保存しなおしてください。")


def read_sheet(path: Path, cfg: Config) -> Sheet:
    from openpyxl import load_workbook
    from openpyxl.xml import DEFUSEDXML
    if not DEFUSEDXML:
        raise BoardError("defusedxml が入っていないため、Excel を安全に読めません。pip install -e . で入れなおしてください。")
    check_file(path, cfg.max_file_mb)
    name = Path(path).name
    try:
        # 値は Excel が保存した値(data_only)。数式のセルかどうかは、もう1つの開き方で見る(値の無い数式を、空と取り違えないため)
        wb_v = load_workbook(path, read_only=True, data_only=True)
        wb_f = load_workbook(path, read_only=True, data_only=False)
    except Exception:
        raise BoardError(f"{name} が壊れているか、xlsx の形ではありません。Excel で開けるか確かめ、保存しなおしてください。") from None
    try:
        if cfg.sheet:
            if cfg.sheet not in wb_v.sheetnames:
                raise BoardError(f"{name} にシート『{cfg.sheet}』がありません。シートの名前か、board.toml の [board] の sheet を直してください。")
            ws_v, ws_f = wb_v[cfg.sheet], wb_f[cfg.sheet]
        else:
            ws_v, ws_f = wb_v.worksheets[0], wb_f.worksheets[0]
        ws_v.reset_dimensions()
        ws_f.reset_dimensions()
        sheet_name = ws_v.title
        all_rows = []
        try:
            for i, (rv, rf) in enumerate(zip(ws_v.iter_rows(values_only=True), ws_f.iter_rows()), 1):
                if i > MAX_ROWS + HEADER_SEARCH_ROWS:
                    raise BoardError(f"{name} の行が多すぎます({MAX_ROWS}行まで)。ファイルを分けて取り込んでください。")
                vals = list(rv)
                missing = {j for j, c in enumerate(rf)
                           if getattr(c, "data_type", None) == "f" and j < len(vals) and vals[j] is None}
                all_rows.append((i, vals, missing))
        except BoardError:
            raise
        except Exception:
            raise BoardError(f"{name} のシート『{sheet_name}』を読む途中で失敗しました。ファイルが壊れていないか、Excel で開いて確かめてください。") from None
    finally:
        wb_v.close()
        wb_f.close()

    required = [f for f in cfg.fields if f.required]
    lookup = {}
    for f in cfg.fields:
        for n in (f.label, *f.aliases):
            lookup[canon(n)] = f
    for i, vals, _ in all_rows[:HEADER_SEARCH_ROWS]:
        cols: dict[str, int] = {}
        dup = None
        unmatched: list[tuple[int, str]] = []
        for j, v in enumerate(vals):
            if is_blank(v):
                continue
            f = lookup.get(canon(v))
            if f is None:
                unmatched.append((j, " ".join(str(v).split())[:60]))  # 改行の入った見出しも1行で見せる
                continue
            if f.key in cols:
                dup = (f, cols[f.key], j)
            else:
                cols[f.key] = j
        hit = sum(1 for f in required if f.key in cols)
        if hit and hit * 2 >= len(required):
            if dup:
                f, a, b = dup
                raise BoardError(f"{name} の{i}行目(見出し)に『{f.label}』にあたる列が2つあります({_col_letter(a)}列と{_col_letter(b)}列)。"
                                 "片方の見出しを変えるか、列を消してください。")
            miss = [f.label for f in required if f.key not in cols]
            if miss:
                raise BoardError(f"{name} の{i}行目を見出しと見ましたが、『{'』『'.join(miss)}』の列がありません。"
                                 "列を足すか、今の見出しの名前を board.toml の aliases に足してください。")
            rows = [r for r in all_rows if r[0] > i and not all(is_blank(v) for v in r[1])]
            return Sheet(sheet_name, i, cols, rows, unmatched)
    labels = "』『".join(f.label for f in required)
    raise BoardError(f"{name} のシート『{sheet_name}』の1〜{HEADER_SEARCH_ROWS}行目に、見出しの行が見つかりません。"
                     f"『{labels}』などの見出しを1行に並べてください。")


def check_headers(sheet: Sheet, cfg: Config) -> dict:
    """見出しの照合の結果。必須の列が無ければ read_sheet がすでに止めているので、ここに来るのは必須でない項目だけ。

    必須でない項目の列が無くても行は読める。だが額(amount)・期日(due)・月別(month_field)の列が無いと、全行の値が空のまま
    突き合わせが「0 = 0 で合う」と出たり、朝の一覧・月別の集計が黙って空になったりする。
    見た目は正常なので人が気づけない。この3つは取り込みを止め、ほかは知らせるだけにする(§4.2)。
    """
    missing = [f for f in cfg.fields if f.key not in sheet.cols]
    roles = []
    if cfg.amount_field:
        roles.append((cfg.amount_field, "額の突き合わせと集計"))
    if cfg.due_field:
        roles.append((cfg.due_field, "朝の一覧(期日の過ぎた・近い案件)"))
    if cfg.month_field:
        roles.append((cfg.get_field(cfg.month_field), "月別の集計"))
    uses: dict[str, list[str]] = {}
    for f, use in roles:
        uses.setdefault(f.key, []).append(use)
    blocking = [f for f in missing if f.key in uses]
    reason = None
    if blocking:
        parts = "、".join(f"『{f.label}』({'と'.join(uses[f.key])}に使う)" for f in blocking)
        reason = (f"{parts}の列が、{sheet.header_row}行目の見出しに見つかりません。この列が無いまま入れると、"
                  "値が全部空のまま突き合わせが「合う」と出てしまうため、取り込みを止めました。"
                  "Excel の見出しを設定の名前にそろえるか、今の見出しの名前を board.toml のその項目の aliases に足してください。")
    return {
        "missing_fields": [{"key": f.key, "label": f.label, "blocking": f.key in uses} for f in missing],
        "unmatched_headers": [{"column": _col_letter(j), "header": h} for j, h in sheet.unmatched],
        "abort_reason": reason,
    }


HEADER_FIX = ("直し方: Excel の見出しを board.toml の label にそろえるか、今の見出しの名前を board.toml の"
              "その項目の aliases に足してください。当たらない見出しの列は取り込みません(要らない列ならそのままでかまいません)。")


def _shown(raw) -> str:
    s = str(_jsonable(raw)).replace("\n", " ")
    return s if len(s) <= 30 else s[:30] + "…"


def parse_rows(sheet: Sheet, cfg: Config, owners: dict[str, str]) -> list[Row]:
    out = []
    for row_no, vals, missing in sheet.rows:
        raw, values, reasons, amount, amount_bad = {}, {}, [], None, False
        for f in cfg.fields:
            j = sheet.cols.get(f.key)
            v = vals[j] if j is not None and j < len(vals) else None
            raw[f.label] = _jsonable(v)
            if j is not None and j in missing:
                amount_bad = amount_bad or f.amount
                reasons.append(f"{row_no}行目の『{f.label}』は数式のセルで、Excel が計算した値が保存されていません。"
                               "Excel で開いて保存しなおすか、値を直接書いてください。")
                continue
            try:
                values[f.key] = normalize(f, v, choices=cfg.order, owners=owners)
            except Problem as p:
                amount_bad = amount_bad or (f.amount and not is_blank(v))
                if is_blank(v):
                    reasons.append(f"{row_no}行目の『{f.label}』が{p.what}。{p.fix}。")
                else:
                    reasons.append(f"{row_no}行目の『{f.label}』が『{_shown(v)}』で、{p.what}。{p.fix}。")
                continue
            if f.amount:
                amount = values[f.key]
        r = Row(row_no, values, raw, reasons, amount, values.get(cfg.key_field.key), amount_unreadable=amount_bad)
        if reasons:
            r.kind = "invalid"
        out.append(r)
    counts: dict[str, list[int]] = {}
    for r in out:
        if r.key:
            counts.setdefault(r.key, []).append(r.row_no)
    for r in out:
        nos = counts.get(r.key, []) if r.key else []
        if len(nos) > 1:
            others = "・".join(str(n) for n in nos if n != r.row_no)
            r.reasons.append(f"{r.row_no}行目の『{cfg.key_field.label}』と同じ値が、{others}行目にもあります。"
                             "どれが正しいかを決め、1行にしてください。")
            # 自分の行に読めない値があれば invalid を先にする(key を直しても、その値は読めないため)
            if r.kind is None:
                r.kind = "duplicate_in_file"
    return out


def classify(rows: list[Row], cfg: Config, ledger: dict[str, dict]) -> None:
    """台帳にある key の行を、same(すべて同じ)か differs(1つでも違う)に分ける。古い Excel で台帳を上書きしないため。"""
    keys = [f.key for f in cfg.fields]
    for r in rows:
        if r.kind is not None or r.key not in ledger:
            continue
        cur = ledger[r.key]
        diff = [cfg.get_field(k).label for k in keys if r.values.get(k) != cur.get(k)]
        if diff:
            r.kind = "differs"
            r.reasons.append(f"{r.row_no}行目は、台帳にある『{cfg.key_field.label}』の行と『{'』『'.join(diff)}』が違います。"
                             "台帳は画面で直されている場合があります。画面で台帳の値を確かめ、直すなら画面で直してください。")
        else:
            r.kind = "same"


def reconcile(rows: list[Row]) -> dict:
    """件数と額の突き合わせ。2つの数え方を別々に行い、合わなければプログラムの誤りとして止める。"""
    amount_excel = 0
    for r in rows:
        if r.amount is not None:
            amount_excel += r.amount
    ins = [r for r in rows if r.kind is None]
    same = [r for r in rows if r.kind == "same"]
    held = [r for r in rows if r.kind in ("invalid", "duplicate_in_file", "differs")]
    amount_checked = sum(r.amount or 0 for r in ins) + sum(r.amount or 0 for r in same) + \
        sum(r.amount for r in held if r.amount is not None)
    rows_total = len(rows)
    return {
        "rows_total": rows_total, "inserted": len(ins), "same": len(same), "held": len(held),
        "amount_excel": amount_excel, "amount_checked": amount_checked,
        "rows_ok": rows_total == len(ins) + len(same) + len(held),
        "amount_ok": amount_excel == amount_checked,
        "amount_unreadable_rows": sum(1 for r in rows if r.amount_unreadable),
    }


KIND_LABEL = {"invalid": "読めない値", "duplicate_in_file": "ファイルの中で重なる行", "differs": "台帳と差がある"}
STATUS_LABEL = {"dry_run": "確かめただけ(台帳には入れていません)", "committed": "台帳に入れました",
                "aborted": "止めました。台帳に何も入れていません"}


def render_report(info: dict, held: list[Row]) -> tuple[str, str]:
    """報告の md と json。保留の理由の文には、直す人のために元の値が入る(このファイルはデータフォルダの中だけに置く)。"""
    lines = [
        f"# 取り込みの報告 {info['import_id']}",
        "",
        f"- ファイル: {info['file_name']}(sha256 {info['file_sha256'][:16]}…)",
        f"- シート: {info['sheet']}(見出しは{info['header_row']}行目)",
        f"- 日時: {info['at']} / 実行: {info['actor']}",
        f"- 結果: {STATUS_LABEL[info['status']]}",
        *([f"- 止めた理由: {info['abort_reason']}"] if info.get("abort_reason") else []),
        "",
        # 件数より先に置く。見出しの当たり違いは、件数・額の数字をまるごと信用できなくするため
        "## 見出しの照合",
        "",
        "- 見つからない列(設定にあるのに Excel に無い): " + ("なし" if not info["missing_fields"] else
            "、".join(f"『{m['label']}』({m['key']}{'・止める' if m['blocking'] else ''})" for m in info["missing_fields"])),
        "- 当たらない見出し(Excel にあるのに設定に無い。読み飛ばします): " + ("なし" if not info["unmatched_headers"] else
            "、".join(f"{u['column']}列『{u['header']}』" for u in info["unmatched_headers"])),
        *([f"- {HEADER_FIX}"] if info["missing_fields"] or info["unmatched_headers"] else []),
        "",
        "## 件数",
        "",
        f"| Excel の行 | 新しく入れる | 台帳と同じ | 保留 | 合うか |",
        "|---:|---:|---:|---:|---|",
        f"| {info['rows_total']} | {info['inserted']} | {info['same']} | {info['held']} | {'合う' if info['rows_ok'] else '合わない'} |",
        "",
        "## 額の突き合わせ(円)",
        "",
        "| Excel で読めた額の合計 | 新しく入れる+台帳と同じ+保留(読めた額) | 合うか |",
        "|---:|---:|---|",
        f"| {info['amount_excel']:,} | {info['amount_checked']:,} | {'合う' if info['amount_ok'] else '合わない'} |",
        "",
        f"- 額が書いてあるのに読めなかった行: {info['amount_unreadable_rows']}行"
        "(この行の額は、上の2つの合計のどちらにも入っていません。保留の一覧で確かめてください)",
        "",
        f"## 保留({len(held)}行)",
        "",
    ]
    if not held:
        lines.append("ありません。")
    for r in held:
        lines.append(f"- {r.row_no}行目({KIND_LABEL[r.kind]})")
        lines += [f"  - {m}" for m in r.reasons]
    lines.append("")
    data = dict(info)
    data["held_rows"] = [{"row_no": r.row_no, "kind": r.kind, "reasons": r.reasons} for r in held]
    return "\n".join(lines), json.dumps(data, ensure_ascii=False, indent=2)
