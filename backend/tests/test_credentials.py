"""A damaged stored password record must fail safely and stay recoverable by the operator."""
import logging
import os

import pytest

from app.credentials import DAMAGED_CREDENTIAL, hash_password, is_valid_hash, verify_password
from conftest import requires_database

VALID = hash_password("fictional-password-123")
DAMAGED = [None, "", "garbage", "zz:yy", "a:b:c", VALID[:-1], VALID + "\n", VALID.upper(),
           VALID.replace(":", ""), VALID + ":" + "0" * 64, "0" * 32 + ":" + "g" * 64, 12345]


def test_valid_hash_round_trip():
    assert is_valid_hash(VALID)
    assert verify_password("fictional-password-123", VALID)
    assert not verify_password("another-password-456", VALID)


@pytest.mark.parametrize("stored", DAMAGED)
def test_damaged_hashes_never_raise_or_match(stored):
    assert not is_valid_hash(stored)
    assert verify_password("fictional-password-123", stored) is False


def damage(value):
    from app.main import db
    with db() as c:
        c.execute("UPDATE staff_credential SET password_hash=%s WHERE username=%s", (value, os.environ["STAFF_USER"]))


def sign_in(client, password=None):
    return client.post("/auth/login", json={"username": os.environ["STAFF_USER"],
                                            "password": password or os.environ["STAFF_PASSWORD"]})


@requires_database
@pytest.mark.parametrize("stored", ["garbage", "a:b:c", VALID[:40]])
def test_login_with_damaged_record_explains_recovery_without_lockout(client, stored):
    from app.main import db
    damage(stored)
    for _ in range(12):
        response = sign_in(client)
        assert response.status_code == 503
        assert response.json()["detail"] == DAMAGED_CREDENTIAL
    with db() as c:
        # No attempt was counted, so the operator reset is not followed by a lockout.
        assert c.execute("SELECT count(*) AS n FROM staff_login_attempt").fetchone()["n"] == 0
    assert client.get("/funding").status_code == 200  # The existing session is unaffected.


@requires_database
def test_password_change_with_damaged_record_fails_safely(client):
    damage("not-a-hash")
    response = client.post("/auth/password", json={"current_password": os.environ["STAFF_PASSWORD"],
                                                   "new_password": "fictional-new-password"})
    assert response.status_code == 503
    assert response.json()["detail"] == DAMAGED_CREDENTIAL
    assert client.get("/funding").status_code == 200


@requires_database
def test_missing_record_and_operator_recovery(client):
    from app.main import db
    from app.reset_password import reset_password
    with db() as c:
        c.execute("DELETE FROM staff_credential")
    assert sign_in(client).status_code == 503
    with db() as c:
        c.execute("INSERT INTO staff_credential(username,password_hash) VALUES (%s,'corrupt')", (os.environ["STAFF_USER"],))
    reset_password("fictional-recovered-password")
    assert sign_in(client).status_code == 401
    assert sign_in(client, "fictional-recovered-password").status_code == 200
    with db() as c:
        assert is_valid_hash(c.execute("SELECT password_hash FROM staff_credential").fetchone()["password_hash"])


@requires_database
def test_startup_reports_damaged_record_without_replacing_it(client, caplog):
    from fastapi.testclient import TestClient
    from app.main import app, db
    damage("corrupt")
    with caplog.at_level(logging.ERROR, logger="asufc"):
        with TestClient(app):
            pass
    assert any("reset_password" in record.getMessage() for record in caplog.records)
    with db() as c:
        assert c.execute("SELECT password_hash FROM staff_credential").fetchone()["password_hash"] == "corrupt"
