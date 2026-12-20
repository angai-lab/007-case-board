"""board.toml を読み、壊れていれば起動を止める(§2)。

業務の言葉(項目の名前・status の名前)は、すべてこのファイルが読む設定の側にある。
プログラムは type と key だけを見て動くので、設定を替えれば別の業種の台帳になる。
"""
import re
import tomllib
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .errors import ConfigError

TYPES = ("key", "text", "longtext", "int_yen", "date", "month", "choice", "owner", "status")
SINGLE_TYPES = ("key", "owner", "status")
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    type: str
    required: bool = False
    max_len: int | None = None
    choices: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    amount: bool = False
    due: bool = False
    title: bool = False


@dataclass
class Config:
    path: Path
    name: str
    approach_days: int
    stale_days: int
    page_size: int
    sheet: str | None
    max_file_mb: int
    fields: list[Field]
    order: list[str]
    terminal: set[str]
    transitions: set[tuple[str, str]]
    back_transitions: set[tuple[str, str]]
    month_field: str | None

    def by_type(self, t: str) -> Field | None:
        return next((f for f in self.fields if f.type == t), None)

    @property
    def key_field(self) -> Field:
        return self.by_type("key")

    @property
    def owner_field(self) -> Field:
        return self.by_type("owner")

    @property
    def status_field(self) -> Field:
        return self.by_type("status")

    @property
    def amount_field(self) -> Field | None:
        return next((f for f in self.fields if f.amount), None)

    @property
    def due_field(self) -> Field | None:
        return next((f for f in self.fields if f.due), None)

    @property
    def title_field(self) -> Field | None:
        return next((f for f in self.fields if f.title), None)

    def get_field(self, key: str) -> Field | None:
        return next((f for f in self.fields if f.key == key), None)

    def meta(self) -> dict:
        """画面が項目を組み立てるための情報。値は含まない。"""
        return {
            "name": self.name,
            "page_size": self.page_size,
            "fields": [
                {"key": f.key, "label": f.label, "type": f.type, "required": f.required, "max_len": f.max_len,
                 "choices": list(self.order) if f.type == "status" else list(f.choices),
                 "amount": f.amount, "due": f.due, "title": f.title}
                for f in self.fields
            ],
            "statuses": {"order": list(self.order), "terminal": sorted(self.terminal, key=self.order.index)},
            "transitions": [list(t) for t in sorted(self.transitions)],
            "back_transitions": [list(t) for t in sorted(self.back_transitions)],
        }


def _int(sec: dict, name: str, default: int, lo: int, hi: int) -> int:
    v = sec.get(name, default)
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        raise ConfigError(f"board.toml の [board] の {name} が {v!r} です。{lo}〜{hi} の整数にしてください。")
    return v


def _str_list(v, where: str) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
        raise ConfigError(f"board.toml の {where} は、空でない文字の並び(例: [\"A\", \"B\"])にしてください。")
    return [x.strip() for x in v]


def _pairs(raw, name: str, order: list[str]) -> set[tuple[str, str]]:
    if raw is None:
        return set()
    if not isinstance(raw, list):
        raise ConfigError(f"board.toml の [[{name}]] の書き方が違います。from と to を持つ表の並びにしてください。")
    out = set()
    for i, t in enumerate(raw, 1):
        a, b = (t or {}).get("from"), (t or {}).get("to")
        for side, v in (("from", a), ("to", b)):
            if v not in order:
                raise ConfigError(f"board.toml の [[{name}]] の{i}つめの {side} = {v!r} が、[statuses] の order にありません。"
                                  "order に書いた名前にそろえてください。")
        if a == b:
            raise ConfigError(f"board.toml の [[{name}]] の{i}つめは、from と to が同じです。消してください。")
        out.add((a, b))
    return out


def parse_config(data: dict, path: Path) -> Config:
    board = data.get("board", {})
    if not isinstance(board, dict):
        raise ConfigError("board.toml の [board] の書き方が違います。")
    raw_fields = data.get("fields")
    if not isinstance(raw_fields, list) or not raw_fields:
        raise ConfigError("board.toml に [[fields]] がありません。列ごとに [[fields]] を書いてください。")
    st = data.get("statuses", {})
    order = _str_list(st.get("order"), "[statuses] の order")
    if len(set(order)) != len(order):
        raise ConfigError("board.toml の [statuses] の order に、同じ名前が2回あります。1回にしてください。")
    terminal = _str_list(st.get("terminal", []) or [], "[statuses] の terminal") if st.get("terminal") else []
    for t in terminal:
        if t not in order:
            raise ConfigError(f"board.toml の [statuses] の terminal の {t!r} が order にありません。order に書いた名前にそろえてください。")

    fields: list[Field] = []
    for i, f in enumerate(raw_fields, 1):
        where = f"board.toml の [[fields]] の{i}つめ"
        if not isinstance(f, dict):
            raise ConfigError(f"{where} の書き方が違います。")
        key, label, typ = f.get("key"), f.get("label"), f.get("type")
        if not isinstance(key, str) or not KEY_RE.match(key):
            raise ConfigError(f"{where} の key = {key!r} が使えません。英小文字で始まる英数字と _ (40字まで)にしてください。")
        where += f"(key = \"{key}\")"
        if not isinstance(label, str) or not label.strip():
            raise ConfigError(f"{where} に label がありません。Excel の見出しと同じ名前を書いてください。")
        if typ not in TYPES:
            raise ConfigError(f"{where} の type = {typ!r} は使えません。{' / '.join(TYPES)} のどれかにしてください。")
        max_len = f.get("max_len")
        if max_len is not None and (not isinstance(max_len, int) or isinstance(max_len, bool) or not 1 <= max_len <= 10000):
            raise ConfigError(f"{where} の max_len は 1〜10000 の整数にしてください。")
        choices = tuple(_str_list(f["choices"], f"{where} の choices")) if "choices" in f else ()
        if typ == "choice" and not choices:
            raise ConfigError(f"{where} は type = \"choice\" なので、choices = [\"…\"] を書いてください。")
        aliases = tuple(_str_list(f["aliases"], f"{where} の aliases")) if "aliases" in f else ()
        flags = {k: f.get(k, False) for k in ("required", "amount", "due", "title")}
        for k, v in flags.items():
            if not isinstance(v, bool):
                raise ConfigError(f"{where} の {k} は true か false にしてください。")
        if flags["amount"] and typ != "int_yen":
            raise ConfigError(f"{where} に amount = true がありますが、type が int_yen ではありません。")
        if flags["due"] and typ != "date":
            raise ConfigError(f"{where} に due = true がありますが、type が date ではありません。")
        if flags["title"] and typ not in ("text", "longtext"):
            raise ConfigError(f"{where} に title = true がありますが、type が text ではありません。")
        required = flags["required"] or typ in ("key", "status")
        fields.append(Field(key, label.strip(), typ, required, max_len, choices, aliases,
                            flags["amount"], flags["due"], flags["title"]))

    keys = [f.key for f in fields]
    for k in keys:
        if keys.count(k) > 1:
            raise ConfigError(f"board.toml の [[fields]] に key = \"{k}\" が2つあります。別の名前にしてください。")
    names = {}
    for f in fields:
        for n in (f.label, *f.aliases):
            c = canon(n)
            if c in names and names[c] != f.key:
                raise ConfigError(f"board.toml の見出しの名前 {n!r} が、key = \"{names[c]}\" と key = \"{f.key}\" の両方にあります。"
                                  "取り込みのときに見分けられないので、片方を変えてください。")
            names[c] = f.key
    for t in SINGLE_TYPES:
        n = sum(1 for f in fields if f.type == t)
        if n != 1:
            raise ConfigError(f"board.toml の [[fields]] に type = \"{t}\" の項目が {n} 個あります。ちょうど1つにしてください。")
    for flag in ("amount", "due", "title"):
        n = sum(1 for f in fields if getattr(f, flag))
        if n > 1:
            raise ConfigError(f"board.toml の [[fields]] に {flag} = true の項目が {n} 個あります。1つまでにしてください。")
    if not any(f.amount for f in fields):
        raise ConfigError("board.toml の [[fields]] に amount = true の項目がありません。集計に使う type = \"int_yen\" の項目に付けてください。")

    month_field = (data.get("summary") or {}).get("month_field")
    if month_field is not None:
        mf = next((f for f in fields if f.key == month_field), None)
        if mf is None or mf.type not in ("month", "date"):
            raise ConfigError(f"board.toml の [summary] の month_field = {month_field!r} は、type が month か date の項目の key にしてください。")

    sheet = board.get("sheet")
    if sheet is not None and (not isinstance(sheet, str) or not sheet):
        raise ConfigError("board.toml の [board] の sheet は、シートの名前(文字)にしてください。")

    return Config(
        path=path,
        name=str(board.get("name", "case-board")),
        approach_days=_int(board, "approach_days", 3, 0, 365),
        stale_days=_int(board, "stale_days", 14, 1, 3650),
        page_size=_int(board, "page_size", 50, 1, 500),
        sheet=sheet,
        max_file_mb=_int(board, "max_file_mb", 20, 1, 200),
        fields=fields,
        order=order,
        terminal=set(terminal),
        transitions=_pairs(data.get("transitions"), "transitions", order),
        back_transitions=_pairs(data.get("back_transitions"), "back_transitions", order),
        month_field=month_field,
    )


def load_config(path: Path) -> Config:
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"設定のファイル {path} がありません。case-board init でデータのフォルダを作ってください。")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        # tomllib の文には行と列が入る。値は入らない
        raise ConfigError(f"{path.name} の書き方が TOML として読めません({e})。その行を直してください。") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{path.name} が UTF-8 で読めません。UTF-8 で保存しなおしてください。") from None
    return parse_config(data, path)


def canon(s) -> str:
    """見出し・選択肢を比べるための形。全角半角と空白の違いを無くす。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(s))).casefold()
