"""Shared fixtures for tests that use an explicitly designated disposable database."""
import os

import pytest

DATABASE = os.getenv("ASUFC_TEST_DATABASE") == "1"
requires_database = pytest.mark.skipif(not DATABASE, reason="Requires disposable PostgreSQL database")
SEED_PROGRAMS = ("ASUFCGR", "ASUFCFSBP", "ASUFCE&W", "ASUFCSIR")


@pytest.fixture
def client():
    from app.main import app, db
    from app.credentials import hash_password
    from fastapi.testclient import TestClient
    assert os.environ["PGDATABASE"] == "asufc_test"
    with TestClient(app) as client:
        with db() as conn:
            conn.execute("TRUNCATE staff_session,staff_login_attempt,funding_transfer,semester,academic_period,purchase_correction,funding_receipt,audit_event,purchase_void,allocation,purchase,budget,funding RESTART IDENTITY CASCADE")
            conn.execute("DELETE FROM program WHERE NOT (code=ANY(%s))", (list(SEED_PROGRAMS),))
            conn.execute("UPDATE staff_credential SET password_hash=%s WHERE username=%s",(hash_password(os.environ["STAFF_PASSWORD"]),os.environ["STAFF_USER"]))
        client.headers["X-ASUFC-Request"]="1"
        assert client.post("/auth/login",json={"username":os.environ["STAFF_USER"],"password":os.environ["STAFF_PASSWORD"]}).status_code==200
        yield client


def create(client,path,data):
    r=client.post(path,json=data)
    assert r.status_code==201,r.text
    return r.json()
