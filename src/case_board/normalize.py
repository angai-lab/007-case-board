"""値の正規化(§4.3)。取り込みと画面からの変更で、同じ関数を使う(§6)。

読めない値は推測で埋めない。Problem を投げ、呼んだ側が「保留」か「断る」にする。
"""
import datetime as dt
import re
import unicodedata

from .config import Field, canon

EXCEL_EPOCH = dt.date(1899, 12, 30)  # Excel(1900年方式)の日付の値の0日目。1900-03-01 より前は扱わない


class Problem(Exception):
    """1つの値が読めなかった。what は「どう読めないか」、fix は「どう直すか」。値そのものは持たない。"""

    def __init__(self, what: str, fix: str):
        super().__init__(what)
        self.what = what
        self.fix = fix


def _nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s).strip()


def is_blank(raw) -> bool:
    return raw is None or (isinstance(raw, str) and raw.strip() == "")


def _num_to_text(raw) -> str:
    # Excel の数値のセルに書かれた key など。1.0 を "1.0" にしない
    if isinstance(raw, float) and raw.is_integer():
        return str(int(raw))
    if isinstance(raw, dt.datetime):
        return raw.date().isoformat() if raw.time() == dt.time(0) else raw.isoformat(sep=" ", timespec="minutes")
    if isinstance(raw, dt.date):
        return raw.isoformat()
    return str(raw)


YEN_AMBIGUOUS = re.compile(r"[約程度頃位〜~\-−ー前後以上以下未満超程億兆?？]")

# 円の値の上限(1兆円、ちょうどは受ける)。案件1件の額として現実にない大きさは打ち間違いと見る。
# 上限が無いと、SQLite の整数(64bit)に入らず保存が 500 で落ち、入っても合計(SUM)があふれて集計・控えが止まる。
# 1兆円 × 数百万件でも 64bit に収まる。
MAX_YEN = 10**12
_YEN_MAX_DIGITS = len(str(MAX_YEN))
_TOO_BIG = ("上限の1兆円を超えています", "1兆円(1000000000000円)以下の整数で書いてください")
# 桁区切りのカンマは3桁ごとの正しい位置だけ受ける。「1,2,3」「12,34,5」を 123・12345 と読むと、打ち間違いを見逃す
_GROUPED = re.compile(r"\d{1,3}(?:,\d{3})+")


def _cap(n: int) -> int:
    if n > MAX_YEN:
        raise Problem(*_TOO_BIG)
    return n


def parse_yen(raw) -> int:
    if isinstance(raw, bool):
        raise Problem("円の値として読めません", "数字で書いてください")
    if isinstance(raw, int):
        if raw < 0:
            raise Problem("負の値です", "0 以上の整数で書いてください")
        return _cap(raw)
    if isinstance(raw, float):
        # Excel の数値のセル。小数の円は、四捨五入か切り捨てかを人が決めることなので、読まない
        if not raw.is_integer():
            raise Problem("小数の値です", "円の整数で書いてください")
        if raw < 0:
            raise Problem("負の値です", "0 以上の整数で書いてください")
        if raw > MAX_YEN:  # int() に通す前に比べる(inf・巨大な値を整数にしない)
            raise Problem(*_TOO_BIG)
        return int(raw)
    if isinstance(raw, (dt.date, dt.datetime)):
        raise Problem("日付になっていて、円の値として読めません", "数字で書いてください")
    s = re.sub(r"\s+", "", _nfkc(str(raw)))
    s = s.removeprefix("¥").removeprefix("\\").removesuffix("円")
    if s.startswith("-") or s.startswith("−") or s.startswith("▲") or s.startswith("△"):
        raise Problem("負の値です", "0 以上の整数で書いてください")
    if "," in s:
        head = s.removesuffix("万").split(".")[0]
        if not _GROUPED.fullmatch(head):
            raise Problem("桁区切りのカンマの位置が正しくありません",
                          "1,200,000 のように3桁ごとに区切るか、カンマを外して書いてください")
        s = s.replace(",", "")
    if re.fullmatch(r"\d+", s):
        # 長すぎる数字の列は int() にかけない(Python の桁数の制限で ValueError になり 500 になるため)
        if len(s.lstrip("0")) > _YEN_MAX_DIGITS:
            raise Problem(*_TOO_BIG)
        return _cap(int(s))
    m = re.fullmatch(r"(\d+)(?:\.(\d+))?万", s)
    if m:
        # 浮動小数を通さない。1.2万 = 12 × 10000 ÷ 10 を整数で計算し、割り切れなければ読まない
        # 小数の後ろの0は値を変えないので落とす(桁が5つ以上残れば、必ず1円未満の端数になる)
        whole, frac = m.group(1), (m.group(2) or "").rstrip("0")
        if len(whole.lstrip("0")) > _YEN_MAX_DIGITS - 4:
            raise Problem(*_TOO_BIG)
        if len(frac) > 4:
            raise Problem("1円未満の端数が出ます", "円の整数で書いてください")
        scaled = int(whole + frac) * 10000
        div = 10 ** len(frac)
        if scaled % div:
            raise Problem("1円未満の端数が出ます", "円の整数で書いてください")
        return _cap(scaled // div)
    if re.fullmatch(r"\d+\.\d+", s):
        raise Problem("小数の値です", "円の整数で書いてください")
    if YEN_AMBIGUOUS.search(s):
        raise Problem("あいまいな書き方で、円の値として読めません", "数字で書いてください(例: 1200000、120万)")
    raise Problem("円の値として読めません", "数字で書いてください(例: 1200000、120万)")


def _mkdate(y: int, m: int, d: int) -> dt.date:
    try:
        return dt.date(y, m, d)
    except ValueError:
        raise Problem("ありえない日付です", "正しい日付(例: 2026/1/5)を書いてください") from None


REIWA_START = dt.date(2019, 5, 1)
_BEFORE_REIWA = ("令和の始まり(2019年5月1日)より前で、令和の日付としてありえません",
                 "西暦(例: 2019/4/1)か、正しい令和の日付で書いてください")


def _reiwa(y: str) -> int:
    # 元年 = 1年。0年は無いが、ここでは年に直すだけにし、範囲は呼ぶ側が REIWA_START と比べて断る
    return 2018 + (1 if y == "元" else int(y))


def parse_date(raw) -> dt.date:
    if isinstance(raw, dt.datetime):
        return raw.date()
    if isinstance(raw, dt.date):
        return raw
    if isinstance(raw, bool):
        raise Problem("日付として読めません", "2026/1/5 のように年・月・日を書いてください")
    if isinstance(raw, (int, float)):
        # 書式が付いていない日付の値(例: 46027)。整数の日だけ受け、1900年3月〜9999年に限る(取り違えを減らす)
        if isinstance(raw, float) and not raw.is_integer():
            raise Problem("日付として読めません", "2026/1/5 のように年・月・日を書いてください")
        n = int(raw)
        if not 61 <= n <= 2958465:
            raise Problem("日付として読めません", "2026/1/5 のように年・月・日を書いてください")
        return EXCEL_EPOCH + dt.timedelta(days=n)
    s = re.sub(r"\s+", "", _nfkc(str(raw)))
    for pat in (r"(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})", r"(\d{4})年(\d{1,2})月(\d{1,2})日?"):
        m = re.fullmatch(pat, s)
        if m:
            return _mkdate(*map(int, m.groups()))
    # 日時の文字(2026-01-05 00:00:00)は、Excel の文字のセルに日時を貼ったときに出る
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:T|)(\d{1,2}):(\d{2})(?::(\d{2}))?", s)
    if m:
        return _mkdate(*map(int, m.groups()[:3]))
    m = re.fullmatch(r"[Rr](元|\d{1,2})[/\-.](\d{1,2})[/\-.](\d{1,2})", s) or \
        re.fullmatch(r"令和(元|\d{1,2})年(\d{1,2})月(\d{1,2})日?", s)
    if m:
        d = _mkdate(_reiwa(m.group(1)), int(m.group(2)), int(m.group(3)))
        # R1.1.1・令和元年4月30日・R0.x は平成の期間。黙って西暦に直すと、和暦の打ち間違いを見逃す
        if d < REIWA_START:
            raise Problem(*_BEFORE_REIWA)
        return d
    if re.fullmatch(r"(\d{1,2})[/月](\d{1,2})日?", s):
        raise Problem("年がありません", "2026/1/5 のように年も書いてください")
    if re.fullmatch(r"(平成|昭和|[HhSs])\S*", s):
        raise Problem("令和より前の和暦は読みません", "西暦(例: 2019/4/1)で書いてください")
    raise Problem("日付として読めません", "2026/1/5 のように年・月・日を書いてください")


def parse_month(raw) -> str:
    if isinstance(raw, (dt.date, dt.datetime)):
        return f"{raw.year:04d}-{raw.month:02d}"
    if not isinstance(raw, (int, float)) or isinstance(raw, bool):
        s = re.sub(r"\s+", "", _nfkc(str(raw)))
        m = re.fullmatch(r"(\d{4})[/\-.](\d{1,2})", s) or re.fullmatch(r"(\d{4})年(\d{1,2})月?", s) or \
            re.fullmatch(r"[Rr](元|\d{1,2})[/\-.](\d{1,2})", s) or re.fullmatch(r"令和(元|\d{1,2})年(\d{1,2})月?", s)
        if m:
            is_reiwa = not (m.group(1).isdigit() and len(m.group(1)) == 4)
            y = _reiwa(m.group(1)) if is_reiwa else int(m.group(1))
            mo = int(m.group(2))
            if not 1 <= mo <= 12:
                raise Problem("ありえない月です", "2026/1 のように年と月を書いてください")
            if is_reiwa and (y, mo) < (REIWA_START.year, REIWA_START.month):
                raise Problem(*_BEFORE_REIWA)
            return f"{y:04d}-{mo:02d}"
    try:
        d = parse_date(raw)
    except Problem:
        raise Problem("年月として読めません", "2026/1 のように年と月を書いてください") from None
    return f"{d.year:04d}-{d.month:02d}"


def match_choice(raw, choices) -> str:
    c = canon(_num_to_text(raw))
    for ch in choices:
        if canon(ch) == c:
            return ch
    raise Problem("選べる値にありません", "次のどれかにしてください: " + " / ".join(choices))


def normalize(f: Field, raw, *, choices=None, owners: dict[str, str] | None = None):
    """1つの値を、台帳に入れる形(文字か整数)にする。空なら None。

    choices は status の項目のときの並び。owners は「比べる形 → ログイン名」の表。
    """
    if is_blank(raw):
        if f.required:
            raise Problem("空です", "値を書いてください(必ず要る項目です)")
        return None
    t = f.type
    if t == "int_yen":
        v = parse_yen(raw)
    elif t == "date":
        v = parse_date(raw).isoformat()
    elif t == "month":
        v = parse_month(raw)
    elif t == "choice":
        v = match_choice(raw, f.choices)
    elif t == "status":
        v = match_choice(raw, choices or ())
    elif t == "owner":
        login = (owners or {}).get(canon(_num_to_text(raw)))
        if login is None:
            raise Problem("登録された利用者にいません", "利用者を先に登録するか、ログイン名か表示名で書いてください")
        v = login
    elif t == "key":
        v = re.sub(r"\s+", "", _nfkc(_num_to_text(raw)))
    else:
        # text / longtext は元の文字を残す(NFKC をかけない)。前後の空白と、改行の揺れだけそろえる
        v = _num_to_text(raw).replace("\r\n", "\n").replace("\r", "\n").strip()
        if t == "text" and "\n" in v:
            v = " ".join(x.strip() for x in v.split("\n") if x.strip())
    if f.max_len is not None and isinstance(v, str) and len(v) > f.max_len:
        raise Problem(f"{len(v)}字あり、{f.max_len}字を超えています", f"{f.max_len}字以内にしてください")
    return v
