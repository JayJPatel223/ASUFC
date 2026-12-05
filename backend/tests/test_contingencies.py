"""Failure, recovery and consistency checks for the integration risks found in testing.

Each test uses fictional records in the disposable test database. Tests that start
separate API processes or a second database clean up after themselves.
"""
import base64
import os
import random
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row

from conftest import create, requires_database

YEAR = "2026-2027"
NEXT = "2027-2028"
BACKEND = Path(__file__).resolve().parents[1]
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAMAAAACCAIAAAASFvFNAAAAFklEQVR4nGP8//8/AwMDAwMDEwMMAAA2BgMB1iHsRQAAAABJRU5ErkJggg==")


def unused_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def configure_years(client):
    for year, start, end in [(YEAR, "2026-09-01", "2027-08-31"), (NEXT, "2027-09-01", "2028-08-31")]:
        create(client, "/academic-years", dict(academic_year=year, starts_on=start, ends_on=end))


def fund(client, name, kind="cash", cents=100_000, year=YEAR, **extra):
    return create(client, "/funding", dict(name=name, academic_year=year, kind=kind, expected_cents=cents,
                                          received_cents=cents) | extra)


def purchase(budget_id, cents, day="2026-11-03", supplier="Fictional Market", **extra):
    return dict(purchase_date=day, supplier=supplier, purchase_type="Groceries", cents=cents,
                allocations=[dict(budget_id=budget_id, cents=cents)]) | extra


def balances(client, year=YEAR):
    """Read every view of a year's balances, check they agree, and return the figures."""
    funding = [f for f in client.get("/funding").json() if f["academic_year"] == year]
    budgets = [b for b in client.get("/budgets").json() if b["academic_year"] == year]
    dashboard = client.get("/dashboard", params={"year": year}).json()
    insights = client.get("/reports/financial-insights", params={"year": year}).json()
    spending = client.get("/reports/spending", params={"year": year}).json()
    ledger = client.get("/reports/reconciliation", params={"year": year}).json()
    assert ledger["ok"], ledger["issues"]
    checked = {row["id"]: row for row in ledger["funding"]}
    assert set(checked) == {f["id"] for f in funding}
    for row in funding:
        check = checked[row["id"]]
        assert (row["capacity_cents"], row["remaining_cents"], row["unallocated_cents"]) == (
            check["capacity_cents"], check["remaining_cents"], check["unallocated_cents"])
    checked_budgets = {row["id"]: row for row in ledger["budgets"]}
    assert set(checked_budgets) == {b["id"] for b in budgets}
    for row in budgets:
        assert (row["cents"], row["remaining"]) == (checked_budgets[row["id"]]["allocated_cents"],
                                                    checked_budgets[row["id"]]["remaining_cents"])
    assert insights["spending"]["totals"] == spending["totals"]
    dashboard_kinds = {row["kind"]: row for row in dashboard["funding"]}
    for kind in ("cash", "credit"):
        rows = [row for row in ledger["funding"] if row["kind"] == kind]
        spent = sum(row["spent_cents"] for row in rows)
        assert spending["totals"][kind + "_cents"] == spent
        assert insights["balances"][kind]["spent_cents"] == spent
        assert insights["balances"][kind]["funding_remaining_cents"] == sum(row["remaining_cents"] for row in rows)
        if kind in dashboard_kinds:
            assert dashboard_kinds[kind]["spent"] == spent
            assert dashboard_kinds[kind]["capacity"] == sum(row["capacity_cents"] for row in rows)
        else:
            assert not rows
    programs = {}
    for row in ledger["budgets"]:
        program = programs.setdefault(row["program_code"], [0, 0])
        program[0] += row["allocated_cents"]
        program[1] += row["spent_cents"]
    assert {row["program_code"]: [row["allocated"], row["spent"]] for row in dashboard["programs"]} == programs
    return {
        "funding": {row["id"]: (row["capacity_cents"], row["remaining_cents"], row["unallocated_cents"]) for row in funding},
        "budgets": {row["id"]: (row["cents"], row["remaining"]) for row in budgets},
        "spent": spending["totals"],
        "purchases": spending["purchase_count"],
    }


# Database outages and lost connections


def test_startup_explains_an_unreachable_database(monkeypatch, caplog):
    from fastapi.testclient import TestClient
    import app.main as main
    monkeypatch.setattr(main, "DATABASE_STARTUP_WAIT", 0)
    monkeypatch.setenv("PGHOST", "127.0.0.1")
    monkeypatch.setenv("PGPORT", str(unused_port()))
    with pytest.raises(psycopg.OperationalError), TestClient(main.app):
        pass
    assert "Could not connect to the finance database" in caplog.text


@requires_database
def test_startup_waits_for_a_database_that_is_still_starting(monkeypatch):
    from fastapi.testclient import TestClient
    import app.main as main
    real, attempts, pauses = main.db, [], []

    def starting():
        attempts.append(1)
        if len(attempts) < 3:
            raise psycopg.OperationalError("the database system is starting up")
        return real()
    monkeypatch.setattr(main, "db", starting)
    monkeypatch.setattr(main, "time", SimpleNamespace(monotonic=time.monotonic, sleep=pauses.append))
    with TestClient(main.app):
        pass
    assert len(attempts) == 3 and pauses == [1, 1]


@requires_database
def test_requests_during_an_outage_get_a_clear_answer_and_change_nothing(client, monkeypatch):
    from app.main import DATABASE_UNAVAILABLE
    budget = create(client, "/budgets", dict(funding_id=fund(client, "Fictional grant")["id"], program_code="ASUFCGR",
                                             cents=50_000))
    before = balances(client)
    with monkeypatch.context() as outage:
        outage.setenv("PGHOST", "127.0.0.1")
        outage.setenv("PGPORT", str(unused_port()))
        for method, path, body in [("GET", "/funding", None), ("POST", "/transactions", purchase(budget["id"], 1_000)),
                                   ("POST", "/auth/login", {"username": "x", "password": "y"})]:
            response = client.request(method, path, json=body)
            assert response.status_code == 503, response.text
            assert response.json() == {"detail": DATABASE_UNAVAILABLE}
            assert response.headers["Retry-After"] == "5"
    assert balances(client) == before
    create(client, "/transactions", purchase(budget["id"], 1_000))


@requires_database
def test_a_connection_lost_mid_change_saves_nothing(client, monkeypatch):
    import app.main as main
    budget = create(client, "/budgets", dict(funding_id=fund(client, "Fictional grant")["id"], program_code="ASUFCGR",
                                             cents=50_000))
    original = create(client, "/transactions", purchase(budget["id"], 2_000))
    before, history, events = balances(client), client.get("/transactions").json(), client.get("/audit").json()
    real_audit = main.audit

    def lose_connection(c, *details):
        # Everything for the change has been written but not committed when the server goes away.
        real_audit(c, *details)
        with psycopg.connect() as admin:
            admin.execute("SELECT pg_terminate_backend(%s)", (c.info.backend_pid,))
        c.execute("SELECT 1")
    monkeypatch.setattr(main, "audit", lose_connection)
    for path, body in [("/transactions", purchase(budget["id"], 3_000)),
                       (f"/transactions/{original['id']}/void", {"reason": "Fictional duplicate"}),
                       (f"/transactions/{original['id']}/correct",
                        {"reason": "Fictional amount fix", "replacement": purchase(budget["id"], 2_500)}),
                       (f"/budgets/{budget['id']}", {"cents": 40_000, "reason": "Fictional adjustment"})]:
        method = "PATCH" if path.startswith("/budgets/") else "POST"
        assert client.request(method, path, json=body).status_code == 503
    monkeypatch.undo()
    assert balances(client) == before
    assert client.get("/transactions").json() == history
    assert client.get("/audit").json() == events
    # The purchase lock was released with the lost connection.
    create(client, "/transactions", purchase(budget["id"], 3_000))


# Balances after budget changes, corrections and voids


@requires_database
def test_budget_adjustments_update_every_balance(client):
    grant = fund(client, "Fictional grant", cents=120_000, received_cents=100_000)
    groceries = create(client, "/budgets", dict(funding_id=grant["id"], program_code="ASUFCGR", cents=40_000))
    breakfast = create(client, "/budgets", dict(funding_id=grant["id"], program_code="ASUFCFSBP", cents=20_000))
    create(client, "/transactions", purchase(groceries["id"], 15_000))
    view = balances(client)
    assert view["funding"][grant["id"]] == (100_000, 85_000, 40_000)
    assert view["budgets"] == {groceries["id"]: (40_000, 25_000), breakfast["id"]: (20_000, 20_000)}

    def adjust(budget, cents):
        return client.patch(f"/budgets/{budget['id']}", json={"cents": cents, "reason": "Fictional plan change"})
    assert adjust(groceries, 30_000).status_code == 200
    view = balances(client)
    assert view["funding"][grant["id"]] == (100_000, 85_000, 50_000)
    assert view["budgets"][groceries["id"]] == (30_000, 15_000)
    assert adjust(groceries, 14_999).status_code == 422  # below what is already spent
    assert adjust(breakfast, 70_001).status_code == 422  # beyond confirmed funding
    assert balances(client) == view
    assert adjust(breakfast, 70_000).status_code == 200
    assert balances(client)["funding"][grant["id"]] == (100_000, 85_000, 0)
    assert client.patch(f"/funding/{grant['id']}/received", json={"received_cents": 120_000}).status_code == 200
    view = balances(client)
    assert view["funding"][grant["id"]] == (120_000, 105_000, 20_000)
    adjustments = [e for e in client.get("/audit").json() if e["action"] == "adjusted"]
    assert len(adjustments) == 2 and {e["details"]["reason"] for e in adjustments} == {"Fictional plan change"}


@requires_database
def test_corrections_and_voids_leave_exact_balances(client):
    cash, credit = fund(client, "Fictional cash"), fund(client, "Fictional credit", kind="credit", cents=50_000)
    groceries = create(client, "/budgets", dict(funding_id=cash["id"], program_code="ASUFCGR", cents=60_000))
    breakfast = create(client, "/budgets", dict(funding_id=credit["id"], program_code="ASUFCFSBP", cents=30_000))
    initial = balances(client)
    split = create(client, "/transactions", dict(purchase(groceries["id"], 10_000), allocations=[
        dict(budget_id=groceries["id"], cents=6_000), dict(budget_id=breakfast["id"], cents=4_000)]))
    view = balances(client)
    assert view["spent"] == {"cash_cents": 6_000, "credit_cents": 4_000}
    assert view["budgets"] == {groceries["id"]: (60_000, 54_000), breakfast["id"]: (30_000, 26_000)}
    corrected = create(client, f"/transactions/{split['id']}/correct", {
        "reason": "Fictional receipt shows one cash payment", "replacement": purchase(groceries["id"], 3_000)})
    view = balances(client)
    assert view["spent"] == {"cash_cents": 3_000, "credit_cents": 0} and view["purchases"] == 1
    assert view["budgets"] == {groceries["id"]: (60_000, 57_000), breakfast["id"]: (30_000, 30_000)}
    assert client.post(f"/transactions/{split['id']}/void", json={"reason": "Again"}).status_code == 409
    assert client.post(f"/transactions/{corrected['id']}/void", json={"reason": "Fictional cancelled order"}).status_code == 200
    assert client.post(f"/transactions/{corrected['id']}/void", json={"reason": "Again"}).status_code == 409
    assert balances(client) == initial
    history = {row["id"]: row for row in client.get("/transactions").json()}
    assert history[split["id"]]["replacement_id"] == corrected["id"]
    assert history[corrected["id"]]["original_id"] == split["id"]
    assert history[corrected["id"]]["status"] == "voided"
    assert history[corrected["id"]]["void_reason"] == "Fictional cancelled order"
    assert [a["cents"] for a in history[split["id"]]["allocations"]] == [6_000, 4_000]


# Persistence and academic years


@requires_database
def test_records_and_sessions_survive_an_application_restart(client):
    from fastapi.testclient import TestClient
    from app.main import app, db, initialize_schema
    configure_years(client)
    grant = fund(client, "Fictional grant", carry_eligible=True)
    budget = create(client, "/budgets", dict(funding_id=grant["id"], program_code="ASUFCGR", cents=30_000))
    bought = create(client, "/transactions", purchase(budget["id"], 4_500))
    create(client, f"/transactions/{bought['id']}/files", {"name": "Fictional receipt.png",
                                                            "content": base64.b64encode(PNG).decode()})
    create(client, f"/funding/{grant['id']}/carry-forward", dict(destination_year=NEXT, cents=10_000, reason="Approved"))
    paths = ["/programs", "/funding", "/budgets", "/transactions", "/audit", "/academic-years", "/funding-transfers",
             f"/transactions/{bought['id']}/files", f"/dashboard?year={YEAR}", f"/dashboard?year={NEXT}"]
    before = {path: client.get(path).json() for path in paths}
    with db() as connection:
        initialize_schema(connection)
        initialize_schema(connection)
    with TestClient(app) as reopened:
        reopened.cookies.update(client.cookies)
        reopened.headers["X-ASUFC-Request"] = "1"
        assert reopened.get("/auth/session").status_code == 200
        assert {path: reopened.get(path).json() for path in paths} == before
        assert balances(reopened) == balances(client)


@requires_database
def test_switching_years_shows_only_that_years_records(client):
    configure_years(client)
    first = fund(client, "Fictional first-year grant", cents=80_000)
    second = fund(client, "Fictional second-year grant", kind="credit", cents=30_000, year=NEXT)
    first_budget = create(client, "/budgets", dict(funding_id=first["id"], program_code="ASUFCGR", cents=50_000))
    second_budget = create(client, "/budgets", dict(funding_id=second["id"], program_code="ASUFCSIR", cents=20_000))
    create(client, "/transactions", purchase(first_budget["id"], 7_000))
    create(client, "/transactions", purchase(second_budget["id"], 2_000, day="2027-10-01", supplier="Fictional Depot"))
    assert client.post("/transactions", json=dict(purchase(first_budget["id"], 1_000), allocations=[
        dict(budget_id=first_budget["id"], cents=500), dict(budget_id=second_budget["id"], cents=500)])).status_code == 422
    for year, grant, budget, spent, other in [(YEAR, first, first_budget, {"cash_cents": 7_000, "credit_cents": 0}, second),
                                              (NEXT, second, second_budget, {"cash_cents": 0, "credit_cents": 2_000}, first)]:
        view = balances(client, year)
        assert set(view["funding"]) == {grant["id"]} and set(view["budgets"]) == {budget["id"]}
        assert view["spent"] == spent and view["purchases"] == 1
        dashboard = client.get("/dashboard", params={"year": year}).json()
        assert [row["kind"] for row in dashboard["funding"]] == [grant["kind"]]
        insights = client.get("/reports/financial-insights", params={"year": year}).json()
        assert other["name"] not in str(insights)
    assert client.get("/dashboard", params={"year": "2028-2029"}).json()["funding"] == []
    assert client.get("/reports/spending", params={"year": "2028-2029"}).json()["purchase_count"] == 0


# Carry-forward


@requires_database
def test_repeated_carry_forward_adds_to_one_next_year_balance(client):
    configure_years(client)
    grant = fund(client, "Fictional carry grant", carry_eligible=True)
    url = f"/funding/{grant['id']}/carry-forward"
    first = create(client, url, dict(destination_year=NEXT, cents=20_000, reason="Approved by funder"))
    second = create(client, url, dict(destination_year=NEXT, cents=15_000, reason="Second approval"))
    assert second["destination_id"] == first["destination_id"]
    destination = first["destination_id"]
    next_year = balances(client, NEXT)
    assert next_year["funding"] == {destination: (35_000, 35_000, 35_000)}
    assert balances(client)["funding"][grant["id"]] == (65_000, 65_000, 65_000)
    assert client.get("/dashboard", params={"year": NEXT}).json()["funding"][0]["carried_in"] == 35_000
    assert client.get("/dashboard", params={"year": YEAR}).json()["funding"][0]["carried_out"] == 35_000
    names = [f["name"] for f in client.get("/funding").json() if f["academic_year"] == NEXT]
    assert names == ["Fictional carry grant"]

    budget = create(client, "/budgets", dict(funding_id=destination, program_code="ASUFCGR", cents=30_000))
    reverse = f"/funding-transfers/{first['id']}/reverse"
    assert client.post(reverse, json={"reason": "Funder withdrew approval"}).status_code == 422
    assert client.patch(f"/budgets/{budget['id']}", json={"cents": 10_000, "reason": "Release"}).status_code == 200
    assert client.post(reverse, json={"reason": "Funder withdrew approval"}).status_code == 200
    assert balances(client, NEXT)["funding"] == {destination: (15_000, 15_000, 5_000)}
    third = create(client, url, dict(destination_year=NEXT, cents=5_000, reason="Revised approval"))
    assert third["destination_id"] == destination
    assert client.post(url, json=dict(destination_year=NEXT, cents=80_001, reason="Too much")).status_code == 422
    current, following = balances(client), balances(client, NEXT)
    assert current["funding"][grant["id"]][0] + following["funding"][destination][0] == 100_000
    transfers = client.get("/funding-transfers").json()
    assert [(t["cents"], t["reversed"]) for t in transfers] == [(5_000, False), (15_000, False), (20_000, True)]
    assert [e["action"] for e in client.get("/audit").json()].count("carried_forward") == 3


@requires_database
def test_simultaneous_carry_forwards_cannot_overdraw(client):
    configure_years(client)
    grant = fund(client, "Fictional carry grant", cents=10_000, carry_eligible=True)

    def carry(_):
        return client.post(f"/funding/{grant['id']}/carry-forward",
                           json=dict(destination_year=NEXT, cents=7_000, reason="Approved")).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(carry, range(2))) == [201, 422]
    assert list(balances(client, NEXT)["funding"].values()) == [(7_000, 7_000, 7_000)]
    assert balances(client)["funding"][grant["id"]] == (3_000, 3_000, 3_000)


@requires_database
def test_the_same_funding_source_cannot_be_recorded_twice(client):
    source = dict(name="Fictional duplicate grant", academic_year=YEAR, kind="cash", expected_cents=5_000, received_cents=5_000)

    def submit(_):
        return client.post("/funding", json=source).status_code
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert sorted(pool.map(submit, range(3))) == [201, 409, 409]
    response = client.post("/funding", json=source | {"name": "  fictional DUPLICATE grant "})
    assert response.status_code == 409 and "already recorded" in response.json()["detail"]
    create(client, "/funding", source | {"kind": "credit"})
    create(client, "/funding", source | {"academic_year": NEXT})
    events = [e for e in client.get("/audit").json() if e["action"] == "created" and e["entity"] == "funding"]
    assert len(events) == 3 and len(client.get("/funding").json()) == 3


# Audit coverage

AUDITED = {
    ("POST", "/programs"): "program_created",
    ("POST", "/funding"): "created",
    ("PATCH", "/funding/{funding_id}/received"): "receipt_confirmed",
    ("PATCH", "/funding/{funding_id}/award"): "award_changed",
    ("PATCH", "/funding/{funding_id}/expiry"): "expiry_changed",
    ("PATCH", "/funding/{funding_id}/eligibility"): "restriction_changed",
    ("PATCH", "/funding/{funding_id}/purchase-type"): "restriction_changed",
    ("PATCH", "/funding/{funding_id}/carry-permission"): "carry_permission_changed",
    ("POST", "/funding/{funding_id}/carry-forward"): "carried_forward",
    ("POST", "/funding-transfers/{transfer_id}/reverse"): "transfer_reversed",
    ("POST", "/budgets"): "created",
    ("PATCH", "/budgets/{budget_id}"): "adjusted",
    ("POST", "/transactions"): "created",
    ("POST", "/transactions/{purchase_id}/void"): "voided",
    ("POST", "/transactions/{purchase_id}/correct"): "corrected",
    ("POST", "/transactions/{purchase_id}/files"): "receipt_uploaded",
    ("POST", "/imports/commit"): "imported",
    ("POST", "/staff-setup"): "starter_applied",
    ("POST", "/purchase-intake/{intake_id}/confirm"): "starter_purchase_confirmed",
    ("POST", "/academic-years"): "created",
    ("PATCH", "/academic-years/{year}"): "adjusted",
    ("POST", "/academic-years/{year}/semesters"): "created",
    ("PATCH", "/academic-years/{year}/semesters/{semester_id}"): "adjusted",
    ("POST", "/auth/password"): "password_changed",
}
READ_ONLY = {
    ("POST", "/auth/logout"): "ends the staff session only",
    ("POST", "/allocation-suggestions"): "suggests allocations without saving",
    ("POST", "/assistant/ask"): "answers questions without saving",
    ("POST", "/imports/preview"): "validates a workbook without saving",
}


def test_every_write_endpoint_is_audited_or_read_only():
    from app.main import router
    routes = {(method, route.path) for route in router.routes
              for method in getattr(route, "methods", ()) if method not in ("GET", "HEAD")}
    assert routes == set(AUDITED) | set(READ_ONLY)


@requires_database
def test_every_financial_change_writes_an_audit_entry(client):
    from openpyxl import Workbook
    from app.importing import FIELDS
    calls = []
    seen = {"count": 0}

    def call(method, template, path, body):
        response = client.request(method, path, json=body)
        assert response.status_code in (200, 201), (path, response.text)
        if template == "/auth/password":
            # A password change ends every session, so sign in again to read the log.
            assert client.post("/auth/login", json={"username": os.environ["STAFF_USER"],
                                                    "password": body["new_password"]}).status_code == 200
        events = client.get("/audit").json()
        new = events[:len(events) - seen["count"]]
        seen["count"] = len(events)
        assert AUDITED[(method, template)] in [e["action"] for e in new], (template, new)
        calls.append((method, template))
        return response.json()

    source = dict(name="Fictional starter grant", academic_year=YEAR, kind="cash", expected_cents=60_000,
                  received_cents=50_000, carry_status="allowed")
    draft = dict(program_code="ASUFCGR", purchase_date="2026-11-04", supplier="Fictional Market",
                 purchase_type="Groceries", cents=1_300)
    call("POST", "/staff-setup", "/staff-setup", {
        "version": 1, "period": {"academic_year": YEAR, "starts_on": "2026-09-01", "ends_on": "2027-08-31"},
        "semesters": [], "funding": [source], "purchases": [draft]})
    grant, = client.get("/funding").json()
    call("POST", "/academic-years", "/academic-years", dict(academic_year=NEXT, starts_on="2027-09-01", ends_on="2028-08-31"))
    call("PATCH", "/academic-years/{year}", f"/academic-years/{NEXT}",
         dict(starts_on="2027-09-01", ends_on="2028-08-30", reason="Fictional calendar"))
    term = call("POST", "/academic-years/{year}/semesters", f"/academic-years/{YEAR}/semesters",
                dict(name="Fall", starts_on="2026-09-01", ends_on="2026-12-31"))
    call("PATCH", "/academic-years/{year}/semesters/{semester_id}", f"/academic-years/{YEAR}/semesters/{term['id']}",
         dict(name="Fall term", starts_on="2026-09-01", ends_on="2026-12-20", reason="Fictional calendar"))
    call("POST", "/programs", "/programs", dict(code="LUNCH", name="Fictional Community Lunch"))
    other = call("POST", "/funding", "/funding", dict(name="Fictional credit", academic_year=YEAR, kind="credit",
                                                       expected_cents=20_000, received_cents=10_000))
    call("PATCH", "/funding/{funding_id}/received", f"/funding/{other['id']}/received", dict(received_cents=15_000))
    call("PATCH", "/funding/{funding_id}/award", f"/funding/{other['id']}/award", dict(expected_cents=25_000, reason="Top-up"))
    call("PATCH", "/funding/{funding_id}/expiry", f"/funding/{other['id']}/expiry", dict(expiry="2027-08-31", reason="Terms"))
    call("PATCH", "/funding/{funding_id}/eligibility", f"/funding/{other['id']}/eligibility", dict(
        eligible_programs=["ASUFCGR", "LUNCH"], eligible_suppliers=[], eligible_purchase_types=[], reason="Terms",
        expected=dict(eligible_programs=[], eligible_suppliers=[], eligible_purchase_types=[])))
    call("PATCH", "/funding/{funding_id}/purchase-type", f"/funding/{other['id']}/purchase-type",
         dict(purchase_type="Groceries", reason="Terms"))
    budget = call("POST", "/budgets", "/budgets", dict(funding_id=grant["id"], program_code="ASUFCGR", cents=20_000))
    call("PATCH", "/budgets/{budget_id}", f"/budgets/{budget['id']}", dict(cents=25_000, reason="Fictional plan"))
    intake, = client.get(f"/purchase-intake?year={YEAR}").json()
    call("POST", "/purchase-intake/{intake_id}/confirm", f"/purchase-intake/{intake['id']}/confirm",
         purchase(budget["id"], 1_300, day="2026-11-04"))
    bought = call("POST", "/transactions", "/transactions", purchase(budget["id"], 2_000))
    call("POST", "/transactions/{purchase_id}/files", f"/transactions/{bought['id']}/files",
         {"name": "Fictional receipt.png", "content": base64.b64encode(PNG).decode()})
    fixed = call("POST", "/transactions/{purchase_id}/correct", f"/transactions/{bought['id']}/correct",
                 {"reason": "Fictional receipt total", "replacement": purchase(budget["id"], 1_800)})
    call("POST", "/transactions/{purchase_id}/void", f"/transactions/{fixed['id']}/void", {"reason": "Fictional return"})
    book = Workbook()
    sheet = book.active
    sheet.append(list(FIELDS))
    sheet.append(["fictional-1", "2026-11-05", "Fictional Market", "Groceries", "", 5, budget["id"]])
    stream = BytesIO()
    book.save(stream)
    call("POST", "/imports/commit", "/imports/commit", dict(
        content_base64=base64.b64encode(stream.getvalue()).decode(), sheet=sheet.title, mapping={k: k for k in FIELDS}))
    call("PATCH", "/funding/{funding_id}/carry-permission", f"/funding/{other['id']}/carry-permission",
         dict(status="allowed", reason="Funder letter"))
    transfer = call("POST", "/funding/{funding_id}/carry-forward", f"/funding/{grant['id']}/carry-forward",
                    dict(destination_year=NEXT, cents=1_000, reason="Approved"))
    call("POST", "/funding-transfers/{transfer_id}/reverse", f"/funding-transfers/{transfer['id']}/reverse",
         {"reason": "Fictional reversal"})
    call("POST", "/auth/password", "/auth/password", dict(current_password=os.environ["STAFF_PASSWORD"],
                                                          new_password="another-fictional-passphrase"))
    assert set(calls) == set(AUDITED)


@requires_database
def test_rejected_changes_leave_no_audit_entry(client):
    grant = fund(client, "Fictional grant", cents=10_000)
    budget = create(client, "/budgets", dict(funding_id=grant["id"], program_code="ASUFCGR", cents=5_000))
    count = len(client.get("/audit").json())
    for method, path, body in [("POST", "/transactions", purchase(budget["id"], 5_001)),
                               ("PATCH", f"/budgets/{budget['id']}", {"cents": 10_001, "reason": "Too much"}),
                               ("POST", "/budgets", dict(funding_id=grant["id"], program_code="ASUFCGR", cents=1)),
                               ("POST", "/transactions/999/void", {"reason": "Unknown"})]:
        assert client.request(method, path, json=body).status_code in (404, 409, 422)
    assert len(client.get("/audit").json()) == count


# Simultaneous changes from one or several application processes


@requires_database
def test_simultaneous_mixed_changes_keep_the_ledger_consistent(client):
    cash, credit = fund(client, "Fictional cash", cents=40_000), fund(client, "Fictional credit", kind="credit", cents=20_000)
    budgets = [create(client, "/budgets", dict(funding_id=cash["id"], program_code="ASUFCGR", cents=15_000)),
               create(client, "/budgets", dict(funding_id=cash["id"], program_code="ASUFCFSBP", cents=15_000)),
               create(client, "/budgets", dict(funding_id=credit["id"], program_code="ASUFCGR", cents=15_000))]
    recorded, lock = [], threading.Lock()
    chooser = random.Random(2663)
    plan = [(chooser.choice(["buy", "buy", "void", "correct", "adjust"]), chooser.choice(budgets)["id"],
             chooser.randrange(500, 6_000, 50)) for _ in range(80)]

    def run(step):
        action, budget_id, cents = step
        with lock:
            target = chooser.choice(recorded) if recorded else None
        if action == "buy" or target is None:
            response = client.post("/transactions", json=purchase(budget_id, cents, supplier=f"Fictional {cents}"))
            if response.status_code == 201:
                with lock:
                    recorded.append(response.json()["id"])
            return "buy", response.status_code
        if action == "void":
            return action, client.post(f"/transactions/{target}/void", json={"reason": "Fictional"}).status_code
        if action == "correct":
            response = client.post(f"/transactions/{target}/correct", json={
                "reason": "Fictional", "replacement": purchase(budget_id, cents, supplier=f"Fictional fix {cents}")})
            if response.status_code == 201:
                with lock:
                    recorded.append(response.json()["id"])
            return action, response.status_code
        return action, client.patch(f"/budgets/{budget_id}", json={"cents": cents * 3, "reason": "Fictional"}).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(run, plan))
    assert {status for _, status in results} <= {200, 201, 409, 422}
    succeeded = {action: sum(1 for a, s in results if a == action and s in (200, 201))
                 for action in ("buy", "void", "correct", "adjust")}
    assert succeeded["buy"] and succeeded["void"] and succeeded["correct"]
    view = balances(client)
    assert all(remaining >= 0 for _, remaining in view["budgets"].values())
    assert all(remaining >= 0 and unallocated >= 0 for _, remaining, unallocated in view["funding"].values())
    actions = [e["action"] for e in client.get("/audit").json()]
    assert actions.count("voided") == succeeded["void"]
    assert actions.count("corrected") == succeeded["correct"]
    assert actions.count("adjusted") == succeeded["adjust"]
    history = client.get("/transactions").json()
    assert len(history) == succeeded["buy"] + succeeded["correct"]
    # A corrected purchase is kept, voided, beside its replacement.
    assert sum(row["status"] == "voided" for row in history) == succeeded["void"] + succeeded["correct"]


@contextmanager
def api_process():
    """Run the API as a separate server process against the same test database."""
    port = unused_port()
    process = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
                               cwd=BACKEND, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(100):
            try:
                httpx.get(base + "/auth/session", timeout=1)
                break
            except httpx.TransportError:
                assert process.poll() is None, "The API process stopped during startup"
                time.sleep(0.1)
        yield process, base
    finally:
        process.kill()
        process.wait(timeout=10)


def session_headers(client):
    return {"X-ASUFC-Request": "1", "Cookie": "asufc_session=" + client.cookies["asufc_session"]}


@requires_database
def test_two_application_processes_cannot_overspend_one_budget(client):
    budget = create(client, "/budgets", dict(funding_id=fund(client, "Fictional grant")["id"], program_code="ASUFCGR",
                                             cents=30_000))
    headers = session_headers(client)
    with api_process() as (_, first), api_process() as (_, second):
        def buy(n):
            base = first if n % 2 else second
            return httpx.post(base + "/transactions", headers=headers, timeout=30,
                              json=purchase(budget["id"], 3_000, supplier=f"Fictional shop {n}")).status_code
        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(buy, range(24)))
        assert sorted(set(results)) == [201, 422] and results.count(201) == 10
        seen = [httpx.get(base + "/budgets", headers=headers).json()[0]["remaining"] for base in (first, second)]
        assert seen == [0, 0]
    assert balances(client)["budgets"][budget["id"]] == (30_000, 0)


@requires_database
def test_server_killed_mid_purchase_leaves_no_partial_records(client):
    """Stands in for a crash or power loss: the API process dies before the change commits."""
    budget = create(client, "/budgets", dict(funding_id=fund(client, "Fictional grant")["id"], program_code="ASUFCGR",
                                             cents=30_000))
    before, events = balances(client), client.get("/audit").json()
    headers = session_headers(client)
    with api_process() as (process, base), psycopg.connect(row_factory=dict_row) as blocker:
        # Hold the purchase just before it commits: its rows are written, the audit insert waits.
        blocker.execute("LOCK TABLE audit_event IN EXCLUSIVE MODE")
        failure = []

        def send():
            try:
                httpx.post(base + "/transactions", headers=headers, json=purchase(budget["id"], 4_000), timeout=30)
            except httpx.TransportError as error:
                failure.append(error)
        request = threading.Thread(target=send)
        request.start()
        with psycopg.connect(row_factory=dict_row, autocommit=True) as observer:
            for _ in range(100):
                waiting = observer.execute("""SELECT pid FROM pg_stat_activity WHERE wait_event_type='Lock'
                    AND query LIKE 'INSERT INTO audit_event%%' AND pid<>pg_backend_pid()""").fetchone()
                if waiting:
                    break
                time.sleep(0.05)
            assert waiting, "The purchase did not reach the audit step"
            process.kill()
            process.wait(timeout=10)
            blocker.rollback()
            request.join(timeout=30)
            assert failure and not request.is_alive()
            for _ in range(100):
                if not observer.execute("SELECT 1 FROM pg_stat_activity WHERE pid=%s", (waiting["pid"],)).fetchone():
                    break
                time.sleep(0.05)
            assert observer.execute("SELECT count(*) AS n FROM purchase").fetchone()["n"] == 0
            assert observer.execute("SELECT count(*) AS n FROM allocation").fetchone()["n"] == 0
    assert balances(client) == before
    assert client.get("/audit").json() == events
    create(client, "/transactions", purchase(budget["id"], 4_000))


# Backup and restore


def can_create_databases():
    with psycopg.connect(row_factory=dict_row) as connection:
        return connection.execute("SELECT rolcreatedb OR rolsuper AS allowed FROM pg_roles WHERE rolname=current_user").fetchone()["allowed"]


@requires_database
def test_backup_restores_every_record_into_a_fresh_ledger(client, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from app.desktop import RestoreRequest, restore_local_backup
    from app.desktop_backup import TABLES, write_backup
    from app.main import app, db, initialize_schema
    if not can_create_databases():
        pytest.skip("The test database role cannot create the scratch restore database")
    configure_years(client)
    create(client, "/programs", dict(code="LUNCH", name="Fictional Community Lunch"))
    grant = fund(client, "Fictional grant", carry_eligible=True, eligible_suppliers=["Fictional Market"])
    credit = fund(client, "Fictional credit", kind="credit", cents=20_000)
    budget = create(client, "/budgets", dict(funding_id=grant["id"], program_code="LUNCH", cents=40_000))
    other = create(client, "/budgets", dict(funding_id=credit["id"], program_code="ASUFCGR", cents=10_000))
    first = create(client, "/transactions", purchase(budget["id"], 2_000))
    create(client, f"/transactions/{first['id']}/files", {"name": "Fictional receipt.png",
                                                           "content": base64.b64encode(PNG).decode()})
    fixed = create(client, f"/transactions/{first['id']}/correct",
                   {"reason": "Fictional fix", "replacement": purchase(budget["id"], 1_500)})
    create(client, "/transactions", purchase(other["id"], 700, supplier="Fictional Depot"))
    assert client.post(f"/transactions/{fixed['id']}/void", json={"reason": "Fictional return"}).status_code == 200
    transfer = create(client, f"/funding/{grant['id']}/carry-forward", dict(destination_year=NEXT, cents=5_000, reason="OK"))
    create(client, f"/funding/{grant['id']}/carry-forward", dict(destination_year=NEXT, cents=3_000, reason="OK"))
    assert client.post(f"/funding-transfers/{transfer['id']}/reverse", json={"reason": "Fictional"}).status_code == 200

    def snapshot(connection):
        return {table: connection.execute(sql.SQL("SELECT * FROM {} ORDER BY 1").format(sql.Identifier(table))).fetchall()
                for table in TABLES}
    archive = tmp_path / "fictional.asufcbak"
    passphrase = "fictional backup passphrase 2026"
    with db() as connection, archive.open("wb") as output:
        write_backup(connection, output, passphrase)
        original = snapshot(connection)
    views = ["/programs", "/funding", "/budgets", "/transactions", "/academic-years", "/funding-transfers",
             f"/dashboard?year={YEAR}", f"/reports/reconciliation?year={YEAR}", f"/reports/reconciliation?year={NEXT}",
             f"/transactions/{first['id']}/files"]
    expected_views = {path: client.get(path).json() for path in views}
    expected_balances = balances(client), balances(client, NEXT)

    scratch = os.environ["PGDATABASE"] + "_restore"
    with psycopg.connect(autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(scratch)))
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(scratch)))
    try:
        monkeypatch.setenv("PGDATABASE", scratch)
        with db() as connection:
            initialize_schema(connection)
        assert restore_local_backup(RestoreRequest(path=str(archive), passphrase=passphrase)) == {"ok": True}
        with db() as connection:
            restored = snapshot(connection)
            restore_event = restored["audit_event"].pop()
            assert restored == original
            assert restore_event["action"] == "backup_restored"
            counts = restore_event["details"]["records"]
            assert counts == {table: len(rows) for table, rows in original.items()
                              if table not in ("staff_credential", "audit_event")}
            assert counts["purchase"] == 3 and counts["funding_transfer"] == 2
        with TestClient(app) as reopened:
            reopened.headers["X-ASUFC-Request"] = "1"
            assert reopened.post("/auth/login", json={"username": os.environ["STAFF_USER"],
                                                     "password": os.environ["STAFF_PASSWORD"]}).status_code == 200
            assert {path: reopened.get(path).json() for path in views} == expected_views
            assert (balances(reopened), balances(reopened, NEXT)) == expected_balances
            # New records continue the restored numbering instead of colliding with it.
            create(reopened, "/transactions", purchase(other["id"], 100, supplier="Fictional after restore"))
    finally:
        monkeypatch.undo()
        with psycopg.connect(autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(scratch)))
