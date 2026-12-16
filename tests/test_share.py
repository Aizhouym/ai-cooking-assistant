from unittest.mock import patch

from fastapi.testclient import TestClient

from app.share import COOKIE_NAME, create_share_app, safe_next


def test_share_gateway_requires_real_secrets():
    with patch.dict("os.environ", {"COOK_SHARE_PASSWORD": "short", "COOK_SHARE_SECRET": "short"}):
        try:
            create_share_app()
        except RuntimeError:
            pass
        else:
            raise AssertionError("The gateway accepted weak secrets")


def test_share_gateway_protects_page_static_files_and_api():
    with patch.dict("os.environ", {"COOK_SHARE_PASSWORD": "a-long-random-share-password", "COOK_SHARE_SECRET": "s" * 48}):
        client = TestClient(create_share_app(), base_url="https://demo.example")
    page = client.get("/", follow_redirects=False)
    assert page.status_code == 303
    assert page.headers["location"].startswith("/_share/login")
    assert client.get("/static/app.js", follow_redirects=False).status_code == 303
    assert client.post("/api/recommend", json={"mode": "pantry", "ingredients": ["eggs"]}).status_code == 401

    assert client.get("/_share/login").status_code == 200
    wrong = client.post("/_share/login", data={"password": "wrong", "next": "/"}, follow_redirects=False)
    assert wrong.status_code == 401
    assert "did not work" in wrong.text
    assert COOKIE_NAME not in client.cookies

    good = client.post("/_share/login", data={"password": "a-long-random-share-password", "next": "/"},
                       follow_redirects=False)
    assert good.status_code == 303
    assert good.headers["location"] == "/"
    assert "Secure" in good.headers["set-cookie"] and "HttpOnly" in good.headers["set-cookie"]
    assert client.get("/").status_code == 200
    assert client.get("/static/app.js").status_code == 200


def test_share_gateway_rejects_external_login_redirects():
    assert safe_next("//evil.example") == "/"
    assert safe_next("/\\evil.example") == "/"
    assert safe_next("/step-2") == "/step-2"
