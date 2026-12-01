import base64
import hashlib
import hmac
import json
import secrets
import time

import pytest

from prompt_manager.orrery_app import app

APP_ID = "promptmgr"
BODY = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def make_token(secret, alg="HS256", **over):
    now = int(time.time())
    claims = {"iss": "orrery", "aud": APP_ID, "sub": "Me@Example.com", "iat": now, "exp": now + 60, "jti": "x"}
    claims.update(over)
    claims = {k: v for k, v in claims.items() if v is not None}
    h, b = b64(json.dumps({"alg": alg, "typ": "JWT"}).encode()), b64(json.dumps(claims).encode())
    sig = b"" if alg == "none" else hmac.new(secret.encode(), f"{h}.{b}".encode(), hashlib.sha256).digest()
    return f"{h}.{b}.{b64(sig)}"


@pytest.fixture
def env(tmp_path, monkeypatch):
    sec = secrets.token_hex(16)
    monkeypatch.setenv("PROMPT_MANAGER_FILE", str(tmp_path / "p.json"))
    monkeypatch.setenv("ORRERY_APP_SECRET", sec)
    monkeypatch.setenv("ALLOWED_EMAILS", "other@example.com, me@example.com")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://localhost:5055/")
    monkeypatch.delenv("ORRERY_APP_ID", raising=False)
    return sec


def post(token=None, body=BODY, **kw):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return app.test_client().post("/mcp", json=body, headers=headers, **kw)


def test_manifest(env):
    r = app.test_client().get("/.well-known/orrery-app.json")
    m = r.get_json()
    assert m["manifestVersion"] == 1 and m["id"] == APP_ID and m["auth"] == "orrery-jwt"
    assert m["baseUrl"] == "http://localhost:5055" and m["mcp"]["url"] == "http://localhost:5055/mcp"
    assert m["suggest"] == {"tool": "suggest_prompts", "label": "Prompts", "minChars": 0}
    assert m["permission"] == "read" and m["capabilities"] == ["table"] and m["deepLinks"] == {}


def test_manifest_503_without_base(env, monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL")
    assert app.test_client().get("/.well-known/orrery-app.json").status_code == 503


def test_token_accepted(env):
    r = post(make_token(env))
    assert r.status_code == 200 and r.get_json()["result"]["tools"]
    assert post(make_token(env, aud=[APP_ID, "z"])).status_code == 200


def test_notification_202(env):
    r = post(make_token(env), body={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r.status_code == 202 and r.data == b""


def test_custom_app_id(env, monkeypatch):
    monkeypatch.setenv("ORRERY_APP_ID", "pm2")
    assert post(make_token(env, aud="pm2")).status_code == 200
    assert post(make_token(env)).status_code == 401


@pytest.mark.parametrize("label,kw", [
    ("wrong aud", dict(aud="other")),
    ("wrong iss", dict(iss="evil")),
    ("expired", dict(iat=int(time.time()) - 200, exp=int(time.time()) - 100)),
    ("future iat", dict(iat=int(time.time()) + 200, exp=int(time.time()) + 300)),
    ("purpose claim", dict(purpose="sso")),
    ("no sub", dict(sub=None)),
    ("NaN exp", dict(exp=float("nan"))),
    ("inf exp", dict(exp=float("inf"))),
    ("bool iat", dict(iat=True)),
])
def test_token_rejected_claims(env, label, kw):
    assert post(make_token(env, **kw)).status_code == 401, label


def test_token_rejected_signature_and_alg(env):
    assert post(make_token("wrong-secret")).status_code == 401
    assert post(make_token(env, alg="none")).status_code == 401
    assert post(make_token(env, alg="HS512")).status_code == 401
    assert post("garbage").status_code == 401
    assert post().status_code == 401


def test_email_not_allowed(env):
    assert post(make_token(env, sub="stranger@example.com")).status_code == 403


def test_allowed_emails_unset_denies(env, monkeypatch, capsys):
    monkeypatch.delenv("ALLOWED_EMAILS")
    assert post(make_token(env)).status_code == 403
    assert env not in capsys.readouterr().err


def test_secret_unset_or_short_401(env, monkeypatch, capsys):
    short = "s" * 31
    monkeypatch.setenv("ORRERY_APP_SECRET", short)
    r = post(make_token(short))
    assert r.status_code == 401 and r.get_json() == {"error": "Unauthorized"}
    monkeypatch.delenv("ORRERY_APP_SECRET")
    r = post(make_token(env))
    assert r.status_code == 401 and "ORRERY" not in r.get_data(as_text=True)


def test_alg_lowercase_missing_and_bad_header(env):
    assert post(make_token(env, alg="hs256")).status_code == 401
    h = b64(b'{"typ":"JWT"}')
    b = b64(json.dumps({"iss": "orrery", "aud": APP_ID, "sub": "me@example.com",
                        "iat": int(time.time()), "exp": int(time.time()) + 60}).encode())
    sig = b64(hmac.new(env.encode(), f"{h}.{b}".encode(), hashlib.sha256).digest())
    assert post(f"{h}.{b}.{sig}").status_code == 401
    h = b64(b"[1,2]")
    sig = b64(hmac.new(env.encode(), f"{h}.{b}".encode(), hashlib.sha256).digest())
    assert post(f"{h}.{b}.{sig}").status_code == 401


def test_non_ascii_sub_403(env, monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", "m\u00e9@example.com")
    assert post(make_token(env, sub="m\u00e9@example.com")).status_code == 403


def test_get_mcp_405(env):
    assert app.test_client().get("/mcp").status_code == 405


def test_run_is_never_debug(monkeypatch):
    from flask import Flask
    from typer.testing import CliRunner
    from prompt_manager.main import app as cli
    calls = []
    monkeypatch.setattr(Flask, "run", lambda self, *a, **kw: calls.append(kw))
    assert CliRunner().invoke(cli, ["serve-orrery", "--port", "5999"]).exit_code == 0
    assert calls == [{"host": "127.0.0.1", "port": 5999, "debug": False, "load_dotenv": False}]


def test_body_rules(env):
    t = make_token(env)
    c = app.test_client()
    h = {"Authorization": f"Bearer {t}"}
    assert c.post("/mcp", data="x", headers=h, content_type="text/plain").status_code == 415
    assert c.post("/mcp", data="{bad", headers=h, content_type="application/json").status_code == 400
    assert c.post("/mcp", data=b"{" + b" " * (300 * 1024), headers=h, content_type="application/json").status_code == 413
