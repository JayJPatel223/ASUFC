"""Classify staff questions locally and present scoped, deterministic ledger facts."""

from calendar import month_name
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from math import log, sqrt
import re
from typing import Literal

Topic = Literal[
    "overview", "funding_balance", "cash_balance", "credit_balance", "budget_balance", "year_spending",
    "this_month", "last_month", "expiring", "unused", "expected", "program_comparison", "allocation", "estimate",
]

EXAMPLES: dict[Topic, tuple[str, ...]] = {
    "overview": (
        "summarize our current financial situation", "give me a financial overview", "recap the ledger",
        "summarize our finances",
        "show a funding and spending summary", "what is our overall financial position",
    ),
    "funding_balance": (
        "how much cash and credit is left", "what are our cash and credit balances", "total remaining balance",
        "show remaining cash and purchasing credits", "how much money do we have left", "how much funding is left",
        "what funding remains overall", "both balances",
    ),
    "cash_balance": (
        "how much cash funding remains", "what is the cash balance left", "cash still available",
        "how much money is left in cash", "remaining cash funding",
    ),
    "credit_balance": (
        "how much purchasing credit is left", "what is the credit balance", "how many credits remain",
        "available buying credits", "remaining purchasing credits",
    ),
    "budget_balance": (
        "how much remains for the breakfast program", "how much do we have left for general restocks",
        "what is left in the program budget", "remaining program budget", "what can breakfast still spend",
        "how much is left for breakfast", "how much is left for events", "budget balance for this program",
    ),
    "year_spending": (
        "how much have we spent this academic year", "total spending this year", "how much did we spend so far",
        "what have we spent year to date", "show annual expense totals", "confirmed purchases this year",
    ),
    "this_month": (
        "how much have we spent this month", "spending this month so far", "what did we spend in the current month",
        "month to date spending", "current month expenses", "purchases made this month",
    ),
    "last_month": (
        "how much did we spend last month", "previous month spending", "total expenses for last month",
        "what did we spend the prior month", "last month's purchase totals",
    ),
    "expiring": (
        "which funding sources expire soon", "what grants are expiring next", "upcoming grant expiry dates",
        "funds that expire within 30 days", "what is due to expire soon",
    ),
    "unused": (
        "which funding sources have unused balances", "show grants with money left over",
        "which sources still have an unspent balance", "list unused funding", "where are our unspent funds",
    ),
    "expected": (
        "which grants have not been received yet", "show pending donations and outstanding grants",
        "what funding are we still waiting for", "show expected funds", "which credits were not received",
        "what money are we still expecting", "what donations are still expected",
    ),
    "program_comparison": (
        "compare spending across programs", "which programs have the highest spending", "rank programs by spending",
        "which program spent the most",
        "compare the program budgets", "program breakdown by amount spent",
    ),
    "allocation": (
        "where could available funding be utilized", "what grant can pay for a purchase", "recommend funding for an expense",
        "help me find eligible allocations", "can I bill an order to a funding source",
    ),
    "estimate": (
        "forecast spending next month", "estimate next month's expenses", "what is the spending projection",
        "project our future spending", "predict next month expenses",
    ),
}
# Question words, filler and contraction fragments ("month's", "haven't") carry no topic.
COMMON = frozenset("""a am an are can could did do does for give have how i in is it me much of on our the to
    we were what which will with yet s t re ve ll d m please us""".split())
# The organization's own name never decides whether a question is about the ledger.
NEUTRAL = frozenset("asufc acadia food cupboard union".split())
PROGRAM_ALIASES = {
    "ASUFCGR": ("general restocks",),
    "ASUFCFSBP": ("breakfast", "foodsharing"),
    "ASUFCE&W": ("events", "workshops"),
    "ASUFCSIR": ("specialty", "specialty restocks"),
}
SOURCE_TOPICS = {"expiring", "unused", "expected"}
# A question needs one of these, a program name, or only ledger vocabulary to be answered.
FINANCE_WORDS = re.compile(r"""\b(spen[dt]\w*|expens\w*|expenditures?|purchas\w*|paid|pay\w*|bought|costs?|
    cash|credits?|budget\w*|fund\w*|grants?|money|dollars?|balances?|allocat\w*|donat\w*|donors?|awards?|
    receipts?|received|ledger|financ\w*|forecast\w*|projections?|estimat\w*|expir\w*|unspent|unused|
    income|revenue|invoices?|suppliers?|programs?)\b""", re.I | re.X)
SPENDING_WORDS = re.compile(r"\b(spen[dt]\w*|expens\w*|expenditures?|purchases?|paid|pay out|bought)\b", re.I)
BALANCE_WORDS = re.compile(r"\b(left|remain\w*|balances?|available|unspent|still have)\b", re.I)
CASH = re.compile(r"\bcash\b", re.I)
CREDIT = re.compile(r"\bcredits?\b", re.I)
RELATIVE_MONTHS = (
    ("this_month", re.compile(r"\b(this|current|present)\s+month\b|\bmonth[\s-]to[\s-]date\b|\bmtd\b", re.I)),
    ("last_month", re.compile(r"\b(last|previous|prior)\s+month\b", re.I)),
    ("estimate", re.compile(r"\b(next|coming|upcoming|following)\s+month\b", re.I)),
)
MONTHS = {name.lower(): number for number, name in enumerate(month_name) if name} | {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9,
    "oct": 10, "nov": 11, "dec": 12,
}
# "May" is also a verb, so it counts as a month only after a preposition or before a year.
NAMED_MONTH = re.compile(r"\b(?:(?:in|for|during|of)\s+(may)\b|(may)\s+(?=20\d{2})|("
                         + "|".join(sorted((name for name in MONTHS if name != "may"), key=len, reverse=True))
                         + r")\b)(?:\s+(20\d{2})\b)?", re.I)
OTHER_PERIODS = re.compile(r"""\b(today|yesterday|tomorrow|tonight|weekly|daily)\b
    |\b(this|last|next|previous|past|current)\s+(week|weekend|fortnight|quarter)\b
    |\b(last|past|previous)\s+\d+\s+(days?|weeks?|months?)\b""", re.I | re.X)
# The classifier learns one spending intent; the named or default period picks the topic.
SPENDING_TOPICS = ("year_spending", "this_month", "last_month")
YEAR_TOKEN = re.compile(r"20\d{2}")
BALANCE_TOPICS = {"cash_balance", "credit_balance", "funding_balance"}

OFF_TOPIC = ("I can only answer questions about the ASUFC finance ledger, such as balances, spending, "
             "budgets and funding, so I can’t answer that question. Choose a topic below to see what I can answer.")
UNMATCHED = ("I answer questions about balances, spending, budgets and funding, but I couldn’t match that "
             "question to one of them. Choose a topic below.")
PERIOD_HELP = ("I report spending for this month, last month and the academic year. "
               "Use Reports with a date range for other periods.")


def words(text):
    return re.findall(r"[a-z0-9]+", text.casefold())


def features(text):
    # Years and month names choose the period (see requested_month), not the topic.
    tokens = [token for token in words(text) if token not in COMMON and token not in NEUTRAL
              and token not in MONTHS and not YEAR_TOKEN.fullmatch(token)]
    return set(tokens) | {" ".join(pair) for pair in zip(tokens, tokens[1:])}


class IntentModel:
    # Each unknown word counts against a match, so a question that merely shares one
    # word with an example ("how many students...") is not mistaken for that example.
    UNKNOWN_WEIGHT = 0.6

    def __init__(self, examples):
        samples = [("spending" if topic in SPENDING_TOPICS else topic, features(text))
                   for topic, group in examples.items() for text in group]
        occurrences = Counter(term for _, terms in samples for term in terms)
        self.weights = {term: log((1 + len(samples)) / (1 + seen)) + 1 for term, seen in occurrences.items()}
        self.vocabulary = frozenset(term for term in self.weights if " " not in term)
        self.unknown = max(self.weights.values()) * self.UNKNOWN_WEIGHT
        self.samples = [(topic, self.vector(terms)) for topic, terms in samples]

    def vector(self, terms):
        weighted = {term: self.weights[term] for term in terms if term in self.weights}
        unknown = sum(1 for term in terms if term not in self.weights and " " not in term)
        length = sqrt(sum(weight * weight for weight in weighted.values()) + unknown * self.unknown ** 2)
        return {term: weight / length for term, weight in weighted.items()}

    def predict(self, question):
        query = self.vector(features(question))
        if not query:
            return None
        scores = {}
        for topic, sample in self.samples:
            score = sum(weight * sample.get(term, 0) for term, weight in query.items())
            scores[topic] = max(scores.get(topic, 0), score)
        (best, score), (_, second), *_ = sorted(scores.items(), key=lambda pair: pair[1], reverse=True)
        return best if score >= 0.38 and score - second >= 0.06 else None


MODEL = IntentModel(EXAMPLES)


def program_phrases(program):
    return [" ".join(words(name)) for name in (program["name"], program["code"], *PROGRAM_ALIASES.get(program["code"], ()))]


def mentioned_programs(question, programs):
    normalized = " " + " ".join(words(question)) + " "
    return [program["code"] for program in programs
            if any(" " + phrase + " " in normalized for phrase in program_phrases(program))]


def without_program_names(question, programs):
    """Replace program names with a common word so custom names do not count as unknown words."""
    normalized = " " + " ".join(words(question)) + " "
    for phrase in sorted((phrase for program in programs for phrase in program_phrases(program)), key=len, reverse=True):
        normalized = normalized.replace(" " + phrase + " ", " program ")
    return normalized.strip()


def off_topic(text):
    if FINANCE_WORDS.search(text):
        return False
    content = [token for token in words(text) if token not in COMMON and token not in NEUTRAL]
    return not content or any(token not in MODEL.vocabulary for token in content)


def month_label(label):
    return f"{month_name[int(label[5:7])]} {label[:4]}"


def requested_month(question, today):
    """Return (topic, message) for a month the question names, or (None, None)."""
    found = {topic for topic, pattern in RELATIVE_MONTHS if pattern.search(question)}
    this_month = today.replace(day=1)
    last_month = (this_month - timedelta(days=1)).replace(day=1)
    for match in NAMED_MONTH.finditer(question):
        number = MONTHS[next(group for group in match.groups()[:3] if group).lower()]
        year = int(match.group(4)) if match.group(4) else today.year if number <= today.month else today.year - 1
        named = date(year, number, 1)
        if named not in (this_month, last_month):
            return None, f"Use Reports with a date range to see spending for {month_label(named.isoformat())}."
        found.add("this_month" if named == this_month else "last_month")
    if OTHER_PERIODS.search(question):
        return None, PERIOD_HELP
    if len(found) > 1:
        return None, "Ask about one month at a time, or use Reports to compare periods."
    return (found.pop() if found else None), None


@dataclass(frozen=True)
class Interpretation:
    status: Literal["topic", "clarify", "unsupported"]
    topic: str | None = None
    message: str | None = None


def interpret(question, programs, year, today):
    """Map a free-text question to one ledger topic, or explain why it cannot be answered."""
    has_program = bool(mentioned_programs(question, programs))
    text = without_program_names(question, programs)
    if not has_program and off_topic(question):
        return Interpretation("unsupported", message=OFF_TOPIC)
    for start, suffix in re.findall(r"\b(20\d{2})[-–](\d{4}|\d{2})\b", question):
        named = start + "-" + (start[:2] + suffix if len(suffix) == 2 else suffix)
        if named != year:
            return Interpretation("clarify", message="Select the academic year named in your question.")
    if set(re.findall(r"\b20\d{2}\b", question)) - set(year.split("-")):
        return Interpretation("clarify", message="Select the academic year named in your question.")
    if re.search(r"\b(last|next) (academic |financial )?year\b|\b(last|this|next) semester\b", question, re.I):
        return Interpretation("clarify", message="Use Reports to select a different year or semester.")

    topic = MODEL.predict(text)
    period_question = topic in ("spending", "overview", "estimate") or (topic is None and SPENDING_WORDS.search(question))
    if period_question or topic == "program_comparison":
        period, message = requested_month(question, today)
        if message:
            return Interpretation("clarify", message=message)
        if period and topic == "program_comparison":
            return Interpretation("clarify", message="Program comparisons cover the academic year. "
                                                     "Use Reports with a date range and program to see one month.")
        if period:
            topic = period
        elif topic == "spending":
            topic = "year_spending"
    if topic in BALANCE_TOPICS or (topic is None and BALANCE_WORDS.search(question)):
        kinds = {kind for kind, pattern in (("cash", CASH), ("credit", CREDIT)) if pattern.search(question)}
        topic = {frozenset({"cash"}): "cash_balance", frozenset({"credit"}): "credit_balance"}.get(
            frozenset(kinds), "funding_balance")
    if topic is None:
        return Interpretation("clarify", message=UNMATCHED)
    return Interpretation("topic", topic=topic)


def money(cents):
    whole, fraction = divmod(abs(int(cents)), 100)
    return f"{'-' if cents < 0 else ''}${whole:,}.{fraction:02d}"


def payment_totals(totals):
    return [f"Cash · {money(totals['cash_cents'])}", f"Purchasing credits · {money(totals['credit_cents'])}"]


def answer(topic, ledger, program, names):
    totals = ledger["spending"]["totals"]
    balances = ledger["balances"]
    scoped_balance = "budget_remaining_cents" if program else "funding_remaining_cents"
    if topic in SOURCE_TOPICS and program:
        return "Funding source details", ["Choose All programs to see source-level receipts, balances and expiry dates."], "Funding & grants"
    if topic == "allocation":
        return "Find eligible funding", [
            "Open Transactions and enter the purchase date, supplier, purchase type, program and amount.",
            "Use Suggest allocations to check eligible budget lines and review the suggested split before saving.",
        ], "Transactions"
    detail = "in the program's allocated budgets" if program else "across recorded funding sources"
    if topic == "funding_balance":
        return "Recorded cash and credit balances", [
            f"Cash · {money(balances['cash'][scoped_balance])} left {detail}",
            f"Purchasing credits · {money(balances['credit'][scoped_balance])} left {detail}",
        ], "Financial insights"
    if topic == "cash_balance" or topic == "credit_balance":
        kind = "cash" if topic == "cash_balance" else "credit"
        title = "Recorded cash balance" if kind == "cash" else "Recorded purchasing credit balance"
        label = "Available in the program's allocated budgets" if program else "Remaining across recorded funding sources"
        return title, [f"{label} · {money(balances[kind][scoped_balance])}"], "Financial insights"
    if topic == "budget_balance":
        return "Remaining allocated budgets", payment_totals({
            kind + "_cents": balances[kind]["budget_remaining_cents"] for kind in ("cash", "credit")
        }), "Financial insights"
    if topic == "year_spending":
        return "Confirmed spending this academic year", payment_totals(totals), "Reports"
    if topic == "this_month":
        month = ledger["current_month"]
        return f"Confirmed spending in {month_label(month['label'])} so far", payment_totals(month), "Reports"
    if topic == "last_month":
        month = ledger["previous_month"]
        return "Confirmed spending in " + month_label(month["label"]), payment_totals(month), "Reports"
    if topic == "program_comparison":
        rows = sorted(ledger["programs"], key=lambda row: (-row["spent_cents"], row["code"], row["kind"]))
        facts = [f"{names[row['code']]} · {row['kind']} · {money(row['spent_cents'])} spent" for row in rows]
        return "Program spending", facts or ["No program budgets match this selection."], "Financial insights"
    if topic == "estimate":
        forecast = ledger["forecast"]
        estimate = forecast["estimate"]
        if estimate:
            return "Spending estimate for " + estimate["label"], payment_totals(estimate) + [forecast["status"]], "Financial insights"
        return "Spending estimate unavailable", [forecast["status"]], "Financial insights"
    if topic in SOURCE_TOPICS:
        rows = ledger["funding"]
        if topic == "expiring":
            facts = [f"{row['name']} · {row['expiry']} · {money(row['remaining_cents'])} {row['kind']} left" for row in rows
                     if row["remaining_cents"] > 0 and row["days_to_expiry"] is not None and 0 <= row["days_to_expiry"] <= 30]
            return "Funding expiring within 30 days", facts or ["No sources with a remaining balance expire within 30 days."], "Funding & grants"
        if topic == "expected":
            facts = [f"{row['name']} · {money(row['unreceived_cents'])} {row['kind']} still expected" for row in rows
                     if row["unreceived_cents"] > 0]
            return "Expected funding", facts or ["No outstanding funding receipts in this year."], "Funding & grants"
        facts = [f"{row['name']} · {money(row['remaining_cents'])} {row['kind']} remaining" for row in rows
                 if row["remaining_cents"] > 0]
        return "Recorded unspent funding", facts or ["No funding source has an unspent recorded balance."], "Funding & grants"
    return "Recorded financial position", [
        f"Confirmed purchases · {ledger['spending']['purchase_count']}",
        f"Cash · {money(totals['cash_cents'])} spent · {money(balances['cash'][scoped_balance])} left",
        f"Purchasing credits · {money(totals['credit_cents'])} spent · {money(balances['credit'][scoped_balance])} left",
    ], "Financial insights"
