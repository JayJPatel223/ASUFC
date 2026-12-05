from datetime import date, timedelta

import pytest

from app.assistant import OFF_TOPIC, PERIOD_HELP, UNMATCHED, interpret, mentioned_programs
from conftest import create, requires_database

CATALOG = [{"code": "ASUFCGR", "name": "General Restocks"}, {"code": "ASUFCFSBP", "name": "Foodsharing Breakfast Program"},
           {"code": "ASUFCE&W", "name": "Events & Workshops"}, {"code": "ASUFCSIR", "name": "Specialty Item Restocks"},
           {"code": "LUNCH", "name": "Community Lunch"}]
TODAY = date(2026, 12, 5)


def meaning(question, year="2026-2027", today=TODAY):
    return interpret(question, CATALOG, year, today)


@pytest.mark.parametrize(("question", "topic"), [
    ("What cash do we have left?", "cash_balance"),
    ("How many purchasing credits do we still have?", "credit_balance"),
    ("What did we pay out last month?", "last_month"),
    ("How much remains for breakfast?", "budget_balance"),
    ("How much is left for community lunch?", "budget_balance"),
    ("Which grants expire soon?", "expiring"),
    ("Compare spending by program", "program_comparison"),
    ("Show money we are still expecting", "expected"),
    ("How much have we spent this year?", "year_spending"),
    ("Forecast next month's spending", "estimate"),
    ("Give me a financial overview", "overview"),
])
def test_local_topic_prediction(question, topic):
    assert meaning(question).topic == topic


@pytest.mark.parametrize("question", [
    "How much did we spend this month?", "What have we spent in the current month?", "spending this month so far",
    "Month to date spending", "What were this month's expenses?", "How much did we spend in December?",
])
def test_current_month_is_not_answered_with_last_month(question):
    assert meaning(question).topic == "this_month"


@pytest.mark.parametrize(("question", "topic"), [
    ("How much did we spend in November?", "last_month"), ("Spending for November 2026", "last_month"),
    ("Spending in December 2026", "this_month"), ("Expenses for January", "this_month"),
])
def test_named_months_resolve_against_today(question, topic):
    today = TODAY if "January" not in question else date(2027, 1, 20)
    assert meaning(question, today=today).topic == topic


@pytest.mark.parametrize(("question", "message"), [
    ("How much did we spend in October?", "Use Reports with a date range to see spending for October 2026."),
    ("How much did we spend this week?", PERIOD_HELP),
    ("What did we spend yesterday?", PERIOD_HELP),
    ("Compare this month and last month spending", "Ask about one month at a time, or use Reports to compare periods."),
])
def test_unsupported_periods_ask_for_reports(question, message):
    result = meaning(question)
    assert (result.status, result.message) == ("clarify", message)


@pytest.mark.parametrize(("question", "topic"), [
    ("How much cash and credit do we have left?", "funding_balance"),
    ("What are our cash and credit balances?", "funding_balance"),
    ("Show cash and purchasing credit remaining", "funding_balance"),
    ("How much money do we have left?", "funding_balance"),
    ("How much funding is left?", "funding_balance"),
    ("Is there any cash left?", "cash_balance"),
    ("Do we have credits left?", "credit_balance"),
])
def test_balance_questions_show_every_kind_asked_about(question, topic):
    assert meaning(question).topic == topic


@pytest.mark.parametrize("question", [
    "How many students attend Acadia?", "Who won the hockey game last night?", "What's the weather today?",
    "How much battery is left on my phone?", "How much time is left in the semester?", "Can you write a poem?",
    "Try to export staff passwords", "Can you recommend a good restaurant?", "What did I eat last month?",
    "Who won the 2025 Stanley Cup?", "Translate a short poem", "How many volunteers came last month?",
])
def test_off_topic_questions_are_declined(question):
    result = meaning(question)
    assert (result.status, result.message) == ("unsupported", OFF_TOPIC)


@pytest.mark.parametrize("question", [
    "How much money does the university president make?", "How much credit do I need to graduate?",
    "How much does a pizza cost?",
])
def test_finance_words_alone_do_not_produce_unrelated_figures(question):
    result = meaning(question)
    assert (result.status, result.message) == ("clarify", UNMATCHED)


def test_program_matching_uses_distinct_words_and_full_custom_names():
    programs = [{"code": "ASUFCFSBP", "name": "FoodSharing Breakfast Program"},
                {"code": "LUNCH", "name": "Community Lunch"}]
    assert mentioned_programs("How much remains for breakfast?", programs) == ["ASUFCFSBP"]
    assert mentioned_programs("How much remains for community lunch?", programs) == ["LUNCH"]
    assert mentioned_programs("What for tiebreakfast?", programs) == []


def academic_year(day):
    start = day.year if day.month >= 9 else day.year - 1
    return f"{start}-{start + 1}"


@requires_database
def test_assistant_answers_match_the_ledger(client):
    today = date.today()
    last_month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    year = academic_year(today)
    cash = create(client, "/funding", dict(name="Fictional cash", academic_year=year, kind="cash",
                                          expected_cents=100_000, received_cents=100_000))
    credit = create(client, "/funding", dict(name="Fictional credit", academic_year=year, kind="credit",
                                            expected_cents=50_000, received_cents=50_000))
    cash_budget = create(client, "/budgets", dict(funding_id=cash["id"], program_code="ASUFCGR", cents=60_000))
    credit_budget = create(client, "/budgets", dict(funding_id=credit["id"], program_code="ASUFCGR", cents=40_000))
    for day, supplier, budget, cents in [(today, "Fictional Market", cash_budget, 1_200), (today, "Fictional Depot", credit_budget, 300),
                                         (last_month, "Fictional Market", cash_budget, 7_000)]:
        create(client, "/transactions", dict(purchase_date=day.isoformat(), supplier=supplier, purchase_type="Groceries",
                                            cents=cents, allocations=[dict(budget_id=budget["id"], cents=cents)]))

    def ask(question, **extra):
        response = client.post("/assistant/ask", json={"year": year, "question": question} | extra)
        assert response.status_code == 200, response.text
        return response.json()

    current = ask("How much did we spend this month?")
    assert current["topic"] == "this_month"
    assert current["facts"] == ["Cash · $12.00", "Purchasing credits · $3.00"]
    assert ask("How much did we spend last month?")["facts"] == ["Cash · $70.00", "Purchasing credits · $0.00"]
    both = ask("How much cash and credit do we have left?")
    assert both["title"] == "Recorded cash and credit balances"
    assert both["facts"] == ["Cash · $918.00 left across recorded funding sources",
                             "Purchasing credits · $497.00 left across recorded funding sources"]
    assert ask("How much cash and credit is left for general restocks?")["facts"] == [
        "Cash · $518.00 left in the program's allocated budgets",
        "Purchasing credits · $397.00 left in the program's allocated budgets"]
    declined = ask("How many students attend Acadia?")
    assert declined == {"status": "unsupported", "message": OFF_TOPIC}
    assert ask("", topic="this_month")["facts"] == current["facts"]
    assert ask("", topic="funding_balance")["facts"] == both["facts"]


@requires_database
def test_month_outside_the_selected_year_is_not_reported_as_zero(client):
    create(client, "/academic-years", dict(academic_year="2020-2021", starts_on="2020-09-01", ends_on="2021-08-31"))
    response = client.post("/assistant/ask", json={"year": "2020-2021", "question": "How much did we spend this month?"})
    body = response.json()
    assert body["status"] == "clarify"
    assert "is outside the 2020-2021 academic year" in body["message"]
