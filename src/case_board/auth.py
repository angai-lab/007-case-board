"""パスワードとセッションの部品(§5)。DB には触らない。"""
import hashlib
import hmac
import secrets

from .errors import BoardError

N, R, P, DKLEN = 2**14, 8, 1, 64
MIN_LEN, MAX_LEN = 12, 256
MAX_FAILS = 5
LOCK_MINUTES = 15
SESSION_HOURS = 8


def check_policy(password: str) -> None:
    if not isinstance(password, str) or len(password) < MIN_LEN:
        raise BoardError(f"パスワードが短すぎます。{MIN_LEN}文字以上にしてください。")
    if len(password) > MAX_LEN:
        raise BoardError(f"パスワードが長すぎます。{MAX_LEN}文字以内にしてください。")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=N, r=R, p=P, dklen=DKLEN)
    return f"scrypt${N}${R}${P}${salt.hex()}${h.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, want = stored.split("$")
        got = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(want) // 2)
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got.hex(), want)


# 無い利用者でも同じだけ時間をかけ、ある名前を応答の速さで探られないようにする
DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
