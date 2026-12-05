"""Programs are created through one audited endpoint with one validation rule set."""
import pytest

from conftest import create, requires_database


def test_one_handler_serves_program_creation():
    from app.main import router
    handlers = [route.endpoint.__name__ for route in router.routes
                if route.path == "/programs" and "POST" in route.methods]
    assert handlers == ["add_program"]


@requires_database
def test_program_codes_are_normalized_unique_and_audited(client):
    row = create(client, "/programs", {"code": " lunch-2 ", "name": "  Community \n Lunch  "})
    assert row == {"code": "LUNCH-2", "name": "Community Lunch"}
    assert any(p["code"] == "LUNCH-2" for p in client.get("/programs").json())
    for duplicate, message in [({"code": "Lunch-2", "name": "Other"}, "That program code already exists"),
                               ({"code": "LUNCH3", "name": "community lunch"}, "A program with that name already exists"),
                               ({"code": "asufcgr", "name": "Copy"}, "That program code already exists")]:
        response = client.post("/programs", json=duplicate)
        assert response.status_code == 409 and response.json()["detail"] == message
    events = [e for e in client.get("/audit").json() if e["action"] == "program_created"]
    assert [e["details"] for e in events] == [{"code": "LUNCH-2", "name": "Community Lunch"}]
    fund = create(client, "/funding", dict(name="Fictional", academic_year="2026-2027", kind="cash",
                                           expected_cents=1000, received_cents=1000))
    create(client, "/budgets", dict(funding_id=fund["id"], program_code="LUNCH-2", cents=500))


@requires_database
@pytest.mark.parametrize("program", [
    {"code": "A", "name": "Too short"}, {"code": "-ABC", "name": "Leading symbol"},
    {"code": "AB CD", "name": "Space"}, {"code": "ABC$", "name": "Symbol"}, {"code": "A" * 41, "name": "Long"},
    {"code": "", "name": "Empty"}, {"code": "GOOD", "name": "   "}, {"code": "GOOD", "name": "N" * 121},
    {"code": "GOOD", "name": "Bad\x00name"},
])
def test_invalid_programs_are_rejected_without_side_effects(client, program):
    response = client.post("/programs", json=program)
    assert response.status_code == 422
    assert response.json()["detail"].startswith(("Program codes need", "Enter a program name"))
    assert {p["code"] for p in client.get("/programs").json()} == {"ASUFCGR", "ASUFCFSBP", "ASUFCE&W", "ASUFCSIR"}
    assert not client.get("/audit").json()
