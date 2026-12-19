def test_create_user_returns_201_with_location(client):
    response = client.post("/api/users", json={"name": "Asha Verma", "email": "Asha@Example.com"})
    assert response.status_code == 201
    body = response.get_json()
    assert body["name"] == "Asha Verma"
    assert body["email"] == "asha@example.com"          # normalised to lower case
    assert body["created_at"].endswith("Z")
    assert response.headers["Location"] == f"/api/users/{body['id']}"


def test_duplicate_email_is_409_whatever_the_case(client, make_user):
    make_user(email="asha@example.com")
    response = client.post("/api/users", json={"name": "Other", "email": "ASHA@example.com"})
    assert response.status_code == 409
    assert response.get_json()["error"]["code"] == "conflict"


def test_invalid_email_is_422_with_the_field_named(client):
    response = client.post("/api/users", json={"name": "Asha", "email": "not-an-email"})
    assert response.status_code == 422
    error = response.get_json()["error"]
    assert error["code"] == "validation_failed"
    assert any(d["field"] == "email" for d in error["details"])


def test_blank_name_is_rejected(client):
    response = client.post("/api/users", json={"name": "   ", "email": "a@example.com"})
    assert response.status_code == 422


def test_unknown_fields_are_rejected_not_ignored(client):
    response = client.post("/api/users", json={"name": "Asha", "email": "a@example.com", "role": "admin"})
    assert response.status_code == 422


def test_missing_or_non_json_body_is_400(client):
    assert client.post("/api/users").status_code == 400
    assert client.post("/api/users", data="name=x", content_type="text/plain").status_code == 400
    assert client.post("/api/users", json=["not", "an", "object"]).status_code == 400


def test_list_users_is_paginated(client, make_user):
    for i in range(5):
        make_user(name=f"User {i}", email=f"user{i}@example.com")
    body = client.get("/api/users?limit=2&offset=2").get_json()
    assert body["total"] == 5
    assert body["limit"] == 2 and body["offset"] == 2
    assert [u["email"] for u in body["items"]] == ["user2@example.com", "user3@example.com"]


def test_bad_pagination_is_422(client):
    assert client.get("/api/users?limit=0").status_code == 422
    assert client.get("/api/users?limit=1000").status_code == 422
    assert client.get("/api/users?offset=-1").status_code == 422
    assert client.get("/api/users?limit=abc").status_code == 422


def test_get_user_includes_broker_accounts(client, make_user, make_account):
    user = make_user()
    make_account(user["id"])
    body = client.get(f"/api/users/{user['id']}").get_json()
    assert len(body["broker_accounts"]) == 1


def test_unknown_user_is_404_in_the_standard_shape(client):
    response = client.get("/api/users/999")
    assert response.status_code == 404
    assert response.get_json() == {"error": {"code": "not_found", "message": "User 999 not found."}}
