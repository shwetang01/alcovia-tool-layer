"""A small question index. Answers stay verbatim and never act as instructions."""

import re

# Map common ways of asking to words used in the questions.
ALIASES = {
    "programme": "program alcovia",
    "session": "sessions",
    "coach": "coaches",
    "mentor": "mentors",
    "reschedule": "rescheduling rescheduled reschedules move moving postpone notice",
    "refund": "refunds refundable reimbursement",
    "long": "length duration minutes",
    "misses": "miss missing missed",
    "contact": "reach message contacting speak talk",
    "report": "reports reporting",
    "workshops": "workshop",
    "change": "changing switch replace different",
    "paused": "pause pausing freeze",
    "roadmap": "roadmaps milestones goals",
    "tracked": "track tracking",
    "payment": "payments pay paying upi cards instalments installments",
    "sibling": "siblings brother sister",
    "discount": "discounts",
    "break": "holiday holidays vacation",
    "protected": "protect privacy private secure security",
    "retention": "renewal renew",
    "escalation": "escalations escalate",
    "certificate": "certificates certification",
    "university": "college universities admissions",
    "applications": "application applying",
}
WORDS = {word: key for key, words in ALIASES.items() for word in words.split()}
COMMON = set("a an the how is can i we do does are what when where my there to if be on get "
             "for with of help policy student students about happens often held accepted".split())
GENERAL = set("session mentor coach programme long hours discount change parents contact".split())


def terms(text):
    text = text.casefold().replace("money back", "refund")
    text = re.sub(r"coach check[ -]?ins?", "session", text)
    return {WORDS.get(w, w) for w in re.findall(r"[a-z0-9]+", text)} - COMMON


def current_faqs(rows):
    latest = {}
    for row in sorted(rows, key=lambda r: r["updated_at"]):
        key = (row["audience"], row["question"].strip().casefold())
        latest[key] = row
    return list(latest.values())


def search(faqs, role, query):
    wanted = terms(query)
    if "change" in wanted and "session" in wanted and "mentor" not in wanted:
        wanted.add("reschedule")
    matches = []
    for faq in faqs:
        if faq["audience"] != "all" and not (role == "coach" and faq["audience"] == "internal"):
            continue
        question = terms(faq["question"])
        shared = wanted & question
        # 'How much does a session cost?' shouldn't return a duration or a no-show rule.
        if not shared:
            continue
        if shared <= GENERAL:
            full_topic = len(shared) > 1 and question <= wanted
            if not full_topic and not wanted <= question:
                continue
        score = (len(shared - GENERAL), len(shared), -len(question - wanted))
        matches.append((score, faq))

    if not matches:
        return []
    best = max(score for score, _ in matches)
    return [
        {key: faq[key] for key in ("faq_id", "question", "answer", "updated_at")}
        for score, faq in matches if score == best
    ]
