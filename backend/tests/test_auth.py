from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from app.security import create_password_reset_token
from tests.fake_supabase import FakeSupabase

SIGNUP = {
    "name": "Ramesh Gowda",
    "phone": "+91 98450 11223",
    "password": "secret123",
    "location": "Mandya",
    "role": "Farmer & Seller",
}


def test_signup_returns_token_and_profile(client: TestClient) -> None:
    response = client.post("/api/auth/signup", json=SIGNUP)
    assert response.status_code == 201, response.text

    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] > 0
    assert body["access_token"]
    assert body["user"]["name"] == "Ramesh Gowda"
    # Phone is normalized when stored.
    assert body["user"]["phone"] == "+919845011223"
    assert "password_hash" not in body["user"]


def test_signup_duplicate_phone_conflicts(client: TestClient) -> None:
    assert client.post("/api/auth/signup", json=SIGNUP).status_code == 201
    response = client.post("/api/auth/signup", json=SIGNUP)
    assert response.status_code == 409


def test_signup_rejects_short_password_and_bad_phone(client: TestClient) -> None:
    short_password = {**SIGNUP, "password": "123"}
    assert client.post("/api/auth/signup", json=short_password).status_code == 422

    bad_phone = {**SIGNUP, "phone": "abc"}
    assert client.post("/api/auth/signup", json=bad_phone).status_code == 422


def test_login_and_me(client: TestClient, auth_headers: dict[str, str]) -> None:
    login = client.post(
        "/api/auth/login",
        json={"phone": "+91 98450 11223", "password": "secret123"},
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]

    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["location"] == "Mandya"

    anonymous = client.get("/api/auth/me")
    assert anonymous.status_code == 401


def test_login_wrong_password(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.post(
        "/api/auth/login",
        json={"phone": "+919845011223", "password": "not-the-password"},
    )
    assert response.status_code == 401


def test_update_profile(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.patch(
        "/api/auth/me",
        headers=auth_headers,
        json={"location": "Hubballi", "role": "Buyer / Trader"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["location"] == "Hubballi"
    assert response.json()["role"] == "Buyer / Trader"


def test_signup_with_email_normalizes_and_returns_email(client: TestClient) -> None:
    response = client.post(
        "/api/auth/signup", json={**SIGNUP, "email": "  Ramesh@Gmail.com "}
    )
    assert response.status_code == 201, response.text
    assert response.json()["user"]["email"] == "ramesh@gmail.com"


def test_signup_duplicate_email_conflicts(client: TestClient) -> None:
    first = client.post("/api/auth/signup", json={**SIGNUP, "email": "farmer@example.com"})
    assert first.status_code == 201

    other_phone = {**SIGNUP, "phone": "+91 97312 44556", "email": "FARMER@example.com"}
    response = client.post("/api/auth/signup", json=other_phone)
    assert response.status_code == 409


def test_update_profile_email(client: TestClient, auth_headers: dict[str, str]) -> None:
    response = client.patch(
        "/api/auth/me", headers=auth_headers, json={"email": "Ramesh@Example.com"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["email"] == "ramesh@example.com"


def test_forgot_password_emails_reset_link_and_resets_password(
    client: TestClient, monkeypatch
) -> None:
    signup = client.post(
        "/api/auth/signup", json={**SIGNUP, "email": "ramesh@gmail.com"}
    )
    assert signup.status_code == 201

    sent: dict = {}
    monkeypatch.setattr(
        "app.routers.auth.send_password_reset_email",
        lambda **kwargs: sent.update(kwargs),
    )

    response = client.post(
        "/api/auth/forgot-password", json={"email": "RAMESH@gmail.com"}
    )
    assert response.status_code == 202, response.text
    assert "If an account" in response.json()["message"]
    assert sent["to_email"] == "ramesh@gmail.com"
    assert sent["name"] == "Ramesh Gowda"
    assert sent["expires_minutes"] > 0
    assert sent["reset_url"].startswith("http://127.0.0.1:8000/?reset_token=")

    token = parse_qs(urlparse(sent["reset_url"]).query)["reset_token"][0]

    reset = client.post(
        "/api/auth/reset-password",
        json={"token": token, "new_password": "newsecret456"},
    )
    assert reset.status_code == 200, reset.text

    old_login = client.post(
        "/api/auth/login",
        json={"phone": "+91 98450 11223", "password": "secret123"},
    )
    assert old_login.status_code == 401

    new_login = client.post(
        "/api/auth/login",
        json={"phone": "+91 98450 11223", "password": "newsecret456"},
    )
    assert new_login.status_code == 200, new_login.text

    # Reset tokens are single-use.
    reuse = client.post(
        "/api/auth/reset-password",
        json={"token": token, "new_password": "anothersecret789"},
    )
    assert reuse.status_code == 400


def test_forgot_password_unknown_email_is_generic(client: TestClient, monkeypatch) -> None:
    called: list[dict] = []
    monkeypatch.setattr(
        "app.routers.auth.send_password_reset_email",
        lambda **kwargs: called.append(kwargs),
    )

    response = client.post(
        "/api/auth/forgot-password", json={"email": "nobody@example.com"}
    )
    assert response.status_code == 202
    assert "If an account" in response.json()["message"]
    assert called == []


def test_forgot_password_without_gmail_logs_link_in_dev(client: TestClient, caplog) -> None:
    signup = client.post(
        "/api/auth/signup", json={**SIGNUP, "email": "ramesh@gmail.com"}
    )
    assert signup.status_code == 201

    with caplog.at_level("WARNING"):
        response = client.post(
            "/api/auth/forgot-password", json={"email": "ramesh@gmail.com"}
        )
    assert response.status_code == 202
    assert "reset_token=" in caplog.text


def test_reset_password_rejects_expired_and_unknown_tokens(
    client: TestClient, fake_db: FakeSupabase
) -> None:
    signup = client.post(
        "/api/auth/signup", json={**SIGNUP, "email": "ramesh@gmail.com"}
    )
    assert signup.status_code == 201
    user_id = signup.json()["user"]["id"]

    token, token_hash = create_password_reset_token()
    fake_db.insert_row(
        "password_reset_tokens",
        {
            "user_id": user_id,
            "token_hash": token_hash,
            "expires_at": "2020-01-01T00:00:00+00:00",
        },
    )
    expired = client.post(
        "/api/auth/reset-password",
        json={"token": token, "new_password": "newsecret456"},
    )
    assert expired.status_code == 400

    unknown = client.post(
        "/api/auth/reset-password",
        json={"token": "unknown-token-that-is-long-enough", "new_password": "newsecret456"},
    )
    assert unknown.status_code == 400


def test_invalid_token_is_rejected(client: TestClient) -> None:
    response = client.get(
        "/api/auth/me", headers={"Authorization": "Bearer not-a-real-token"}
    )
    assert response.status_code == 401
