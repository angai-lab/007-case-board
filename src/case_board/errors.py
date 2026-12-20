"""利用者に見せるエラー。文は日本語で「何が・どこで・どう直すか」。

`status` は Web の層がそのまま HTTP の status code に使う。CLI は `exit_code` を使う。
"""


class BoardError(Exception):
    """入力や使い方の誤り。文は利用者にそのまま見せてよいものだけを入れる。"""

    status = 400
    exit_code = 2


class ConfigError(BoardError):
    """board.toml の誤り。起動を止める。"""


class ValidationError(BoardError):
    """値の検査に通らなかった。problems に項目ごとの文を持つ(画面で項目の横に出すため)。"""

    def __init__(self, message: str, problems: list[dict] | None = None):
        super().__init__(message)
        self.problems = problems or []


class AuthRequired(BoardError):
    """ログインしていない・セッションが切れた。"""

    status = 401


class LoginFailed(BoardError):
    """ログイン名かパスワードが違う。どちらが違うかは言わない(ある名前を探られないため)。"""

    status = 401


class Locked(BoardError):
    """続けて間違えたので、しばらく断っている。"""

    status = 429


class Forbidden(BoardError):
    """役割が足りない。画面で隠すだけでなく、ここで断る。"""

    status = 403
    exit_code = 3


class NotFound(BoardError):
    status = 404


class Conflict(BoardError):
    """先にだれかが保存していた。detail に、開いたときの版から変わった項目を持つ。

    detail = {"current_version": int, "changes": [{"field", "label", "value", "by", "by_name", "at"}]}
    """

    status = 409

    def __init__(self, message: str, detail: dict):
        super().__init__(message)
        self.detail = detail
