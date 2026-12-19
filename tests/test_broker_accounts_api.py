from app.extensions import db
from app.models import BrokerAccount
from app.utils.crypto import decrypt_secret


def test_add_broker_account(client, make_user):
    user = make_user()
    response = client.post(f"/api/users/{user['id']}/broker-accounts",
                           json={"login": 5012345, "password": "s3cret", "server": "Demo-Server"})
    assert response.status_code == 201
    body = response.get_json()
    assert body["login"] == 5012345 and body["server"] == "Demo-Server"
    assert body["is_active"] is True and body["last_synced_at"] is None
    assert response.headers["Location"] == f"/api/broker-accounts/{body['id']}"


def test_the_password_is_never_returned(client, make_user, make_account):
    user = make_user()
    account = make_account(user["id"], password="s3cret")
    for body in (account,
                 client.get(f"/api/broker-accounts/{account['id']}").get_json(),
                 client.get(f"/api/users/{user['id']}").get_json()):
        assert "s3cret" not in str(body)
        assert "password" not in str(body)


def test_the_password_is_encrypted_at_rest(make_user, make_account):
    account = make_account(make_user()["id"], password="s3cret")
    stored = db.session.get(BrokerAccount, account["id"]).password_encrypted
    assert stored != "s3cret"
    assert decrypt_secret(stored) == "s3cret"


def test_account_for_unknown_user_is_404(client):
    response = client.post("/api/users/42/broker-accounts",
                           json={"login": 1, "password": "x", "server": "S"})
    assert response.status_code == 404


def test_same_login_on_same_server_is_409(client, make_user, make_account):
    user = make_user()
    make_account(user["id"], login=777, server="Demo-Server")
    response = client.post(f"/api/users/{user['id']}/broker-accounts",
                           json={"login": 777, "password": "x", "server": "Demo-Server"})
    assert response.status_code == 409


def test_same_login_on_another_server_is_allowed(make_user, make_account):
    user = make_user()
    make_account(user["id"], login=777, server="Server-A")
    make_account(user["id"], login=777, server="Server-B")


def test_invalid_login_is_422(client, make_user):
    user = make_user()
    for login in (0, -5, "abc"):
        response = client.post(f"/api/users/{user['id']}/broker-accounts",
                               json={"login": login, "password": "x", "server": "S"})
        assert response.status_code == 422, login


def test_missing_password_is_422(client, make_user):
    user = make_user()
    response = client.post(f"/api/users/{user['id']}/broker-accounts", json={"login": 1, "server": "S"})
    assert response.status_code == 422


def test_list_accounts_for_a_user(client, make_user, make_account):
    user = make_user()
    make_account(user["id"], login=1)
    make_account(user["id"], login=2)
    body = client.get(f"/api/users/{user['id']}/broker-accounts").get_json()
    assert body["total"] == 2
    assert [a["login"] for a in body["items"]] == [1, 2]


def test_unknown_account_is_404(client):
    assert client.get("/api/broker-accounts/999").status_code == 404
