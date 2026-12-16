"""Password-protected ASGI entrypoint for a small, temporary demo."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import html
import os
import time
from urllib.parse import quote

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.main import app as cooking_app, lifespan

COOKIE_NAME = "cook_tonight_demo"
SESSION_SECONDS = 7 * 24 * 60 * 60


def safe_next(value: str) -> str:
    return value if (value.startswith("/") and not value.startswith("//")
                     and "\\" not in value and all(ord(character) >= 32 for character in value)) else "/"


def login_page(next_path: str = "/", error: str = "") -> HTMLResponse:
    next_path = html.escape(safe_next(next_path), quote=True)
    message = f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ""
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Cook Tonight · Private demo</title>
<style>
:root{{--green:#275b3d;--ink:#26362c;--cream:#f7f4ec}}
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;background:var(--cream);color:var(--ink);font-family:Inter,Arial,sans-serif}}
.card{{width:min(100%,420px);padding:36px;border:1px solid #e8e6da;border-radius:24px;background:#fffefa;box-shadow:0 20px 65px rgba(35,55,38,.08)}}
.brand{{display:flex;align-items:center;gap:10px;font-size:19px;font-weight:800;letter-spacing:-.04em}}.mark{{display:grid;place-items:center;width:32px;height:32px;background:var(--green);border-radius:10px;color:#fff;font-size:25px;font-weight:400}}.dot{{color:#dc7a42}}
.eyebrow{{margin:38px 0 10px;color:#dc7a42;font-size:10px;font-weight:800;letter-spacing:.15em}}h1{{margin:0;font-family:Georgia,serif;font-size:34px;letter-spacing:-.05em}}p{{color:#718074;font-size:13px;line-height:1.7}}label{{display:block;margin:25px 0 8px;font-size:12px;font-weight:700}}input{{width:100%;padding:14px;border:1px solid #d8ded2;border-radius:10px;font:inherit;font-size:14px}}input:focus{{outline:3px solid #c5dfc7;border-color:var(--green)}}button{{width:100%;margin-top:15px;padding:14px;border:0;border-radius:10px;background:var(--green);color:#fff;font:inherit;font-size:13px;font-weight:800;cursor:pointer}}button:hover{{background:#1d4930}}.error{{padding:10px 12px;border-radius:9px;background:#fff0e9;color:#9e482b}}
</style></head><body><main class="card"><div class="brand"><span class="mark">✳</span>Cook Tonight<span class="dot">.</span></div>
<div class="eyebrow">PRIVATE COOKING DEMO</div><h1>Welcome to the kitchen.</h1>
<p>Enter the shared password to explore recipes. Ask the person who sent you this link for the password.</p>
{message}<form method="post" action="/_share/login"><input type="hidden" name="next" value="{next_path}">
<label for="password">Shared password</label><input id="password" name="password" type="password" autocomplete="current-password" required autofocus>
<button type="submit">Enter Cook Tonight →</button></form></main></body></html>"""
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


def create_share_app() -> FastAPI:
    password = os.getenv("COOK_SHARE_PASSWORD", "")
    secret = os.getenv("COOK_SHARE_SECRET", "")
    if len(password) < 20 or len(secret) < 32:
        raise RuntimeError("COOK_SHARE_PASSWORD and COOK_SHARE_SECRET must be long random values.")
    signing_key = secret.encode("utf-8")
    share_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    def sign(expiry: int) -> str:
        payload = str(expiry).encode("ascii")
        digest = hmac.new(signing_key, payload, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(payload + b"." + digest).decode("ascii").rstrip("=")

    def authorized(value: str | None) -> bool:
        if not value or len(value) > 200:
            return False
        try:
            raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
            payload, digest = raw.split(b".", 1)
            expiry = int(payload.decode("ascii"))
        except (ValueError, UnicodeError, binascii.Error):
            return False
        expected = hmac.new(signing_key, payload, hashlib.sha256).digest()
        return expiry > time.time() and hmac.compare_digest(digest, expected)

    @share_app.middleware("http")
    async def require_login(request: Request, call_next):
        if request.url.path == "/_share/login" or authorized(request.cookies.get(COOKIE_NAME)):
            return await call_next(request)
        if request.method not in {"GET", "HEAD"}:
            return JSONResponse({"detail": "Demo session expired. Reload to sign in."}, status_code=401)
        destination = quote(safe_next(request.url.path + (f"?{request.url.query}" if request.url.query else "")), safe="")
        return RedirectResponse(f"/_share/login?next={destination}", status_code=303)

    @share_app.get("/_share/login", response_class=HTMLResponse)
    async def show_login(next: str = "/"):
        return login_page(next)

    @share_app.post("/_share/login")
    async def submit_login(password_input: str = Form(alias="password"), next: str = Form(default="/")):
        if not hmac.compare_digest(password_input, password):
            response = login_page(next, "That password did not work. Please try again.")
            response.status_code = 401
            return response
        response = RedirectResponse(safe_next(next), status_code=303)
        response.set_cookie(COOKIE_NAME, sign(int(time.time()) + SESSION_SECONDS),
                            max_age=SESSION_SECONDS, path="/", secure=True, httponly=True, samesite="lax")
        response.headers["Cache-Control"] = "no-store"
        return response

    share_app.mount("/", cooking_app)
    return share_app
