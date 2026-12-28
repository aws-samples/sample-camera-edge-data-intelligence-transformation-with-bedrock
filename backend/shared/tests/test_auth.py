"""
shared/auth.py の verify_jwt_token のテスト（JWT ライブラリ置き換えの回帰確認）

ネットワークは使わない。JWKs は monkeypatch で差し替える。
"""
import asyncio
import base64
import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '../..')))

jwt = pytest.importorskip("jwt")
pytest.importorskip("fastapi")
pytest.importorskip("requests")
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402

from shared import auth  # noqa: E402

KID = "test-kid"
ISS = "https://cognito-idp.ap-northeast-1.amazonaws.com/ap-northeast-1_TEST"


def _b64(n: int) -> str:
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _make_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk(private_key, kid=KID):
    nums = private_key.public_key().public_numbers()
    return {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": kid,
            "n": _b64(nums.n), "e": _b64(nums.e)}


def _pem(private_key):
    return private_key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption())


def _public_pem(private_key):
    return private_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


class _Req:
    def __init__(self, token):
        self.headers = {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="module")
def good_key():
    return _make_key()


@pytest.fixture(autouse=True)
def patch_jwks(monkeypatch, good_key):
    jwks = {"keys": [_jwk(good_key)]}
    monkeypatch.setattr(auth, "get_cognito_jwks", lambda: jwks)
    monkeypatch.setattr(auth, "_refresh_jwks_cache", lambda: jwks)


def _claims(**over):
    now = int(time.time())
    c = {"sub": "user-1", "iss": ISS, "token_use": "access", "client_id": "app",
         "cognito:groups": ["admin"], "iat": now, "exp": now + 600}
    c.update(over)
    return c


def _sign(key, claims, kid=KID, alg="RS256"):
    return jwt.encode(claims, _pem(key), algorithm=alg, headers={"kid": kid})


def _verify(token):
    return asyncio.run(auth.verify_jwt_token(_Req(token)))


def test_valid_token(good_key):
    claims = _verify(_sign(good_key, _claims()))
    assert claims["sub"] == "user-1"
    assert claims["cognito:groups"] == ["admin"]


def test_expired_token(good_key):
    assert _verify(_sign(good_key, _claims(exp=int(time.time()) - 10))) is None


def test_wrong_signature(good_key):
    other = _make_key()
    assert _verify(_sign(other, _claims())) is None


def test_tampered_payload(good_key):
    h, _, s = _sign(good_key, _claims()).split(".")
    p = base64.urlsafe_b64encode(json.dumps(_claims(sub="evil")).encode()).rstrip(b"=").decode()
    assert _verify(f"{h}.{p}.{s}") is None


def test_alg_none(good_key):
    h = base64.urlsafe_b64encode(json.dumps({"alg": "none", "kid": KID}).encode()).rstrip(b"=").decode()
    p = base64.urlsafe_b64encode(json.dumps(_claims()).encode()).rstrip(b"=").decode()
    assert _verify(f"{h}.{p}.") is None


def test_alg_hs256_with_public_key_as_secret(good_key):
    # 公開鍵(PEM)を HMAC 秘密鍵にして署名する典型的な alg すり替え
    import hmac, hashlib
    h = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT", "kid": KID}).encode()).rstrip(b"=").decode()
    p = base64.urlsafe_b64encode(json.dumps(_claims()).encode()).rstrip(b"=").decode()
    sig = hmac.new(_public_pem(good_key), f"{h}.{p}".encode(), hashlib.sha256).digest()
    s = base64.urlsafe_b64encode(sig).rstrip(b"=").decode()
    assert _verify(f"{h}.{p}.{s}") is None


def test_unknown_kid(good_key):
    assert _verify(_sign(good_key, _claims(), kid="other-kid")) is None


def test_garbage_token():
    assert _verify("not-a-jwt") is None


def test_aud_and_iss_are_not_checked(good_key):
    # 現行仕様（python-jose 時代から同じ）: aud / iss は検証しない。署名と exp だけ見る。
    # 検証を足す場合は別 PR で、このテストを更新する。
    claims = _verify(_sign(good_key, _claims(iss="https://evil.example", aud="other-app")))
    assert claims is not None
