"""Normalize answers without making requests or retaining household state."""

from math import isfinite
import re

# Explicit unknown export is represented by null. An omitted export is unanswered.
QUESTIONS = (
    ("annualImportKwh", "Hvor mange kWh køber du fra elnettet om året?",
     "How many kWh do you buy from the grid each year?", None,
     "Et skøn er fint. Du kan gange en typisk måneds forbrug med 12, men forbruget kan variere med årstiden.",
     "An estimate is fine. You can multiply a typical month by 12, but usage may vary by season."),
    ("region", "Bor du vest eller øst for Storebælt?",
     "Do you live west or east of the Great Belt?",
     (("DK1", "Vest (Jylland og Fyn)", "West (Jutland and Funen)"),
      ("DK2", "Øst (Sjælland, Lolland-Falster og Bornholm)", "East (Zealand, Lolland-Falster and Bornholm)")),
     None, None),
    ("payment", "Vil du kun betale efter forbrug, eller er aconto også i orden?",
     "Would you like to pay only for actual usage, or is advance billing also acceptable?",
     (("consumption", "Kun efter forbrug", "Actual usage only"), ("either", "Begge er i orden", "Either")),
     "Aconto betyder, at du betaler et skøn på forhånd.", "With advance billing you pay an estimate up front."),
    ("includeIntro", "Vil du se introtilbud, selv om prisen kan stige bagefter?",
     "Would you like to see introductory offers even if the price can rise afterwards?",
     ((True, "Ja", "Yes"), (False, "Nej", "No")),
     "Hvis du er i tvivl, kan vi starte uden introtilbud og sammenligne bagefter.",
     "If you are unsure, we can start without introductory offers and compare afterwards."),
    ("priceType", "Vil du have variabel pris, fast pris eller se begge hver for sig?",
     "Would you prefer a variable price, a fixed price, or to see both in separate groups?",
     (("variable", "Variabel", "Variable"), ("fixed", "Fast", "Fixed"), ("both", "Begge", "Both")),
     "Variabel pris følger markedet. Fast pris låser elprisen i en angivet periode.",
     "A variable price follows the market. A fixed price locks the energy rate for a stated period."),
    ("sellSolar", "Har du solceller, og vil du sælge overskudsstrøm til samme selskab?",
     "Do you have solar panels and want to sell surplus electricity to the same supplier?",
     ((True, "Ja", "Yes"), (False, "Nej", "No")), None, None),
    ("annualExportKwh", "Hvor mange kWh sælger du til nettet om året?",
     "How many kWh do you sell to the grid each year?",
     ((None, "Ved ikke", "Unknown"),), None, None),
)
OPTIONAL_BOOLEANS = ("certification", "guaranteesOfOrigin", "includeDiscounts")
ELIGIBILITY_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
MAX_ANNUAL_KWH = 1_000_000
MAX_ELIGIBILITY_ANSWERS = 64


def normalize_profile(profile):
    """Return canonical answers and safe, field-level validation errors."""
    answers = {}
    invalid = []
    for key, _, _, options, _, _ in QUESTIONS:
        if key not in profile:
            continue
        value = profile[key]
        if key == "annualExportKwh" and profile.get("sellSolar") is False:
            continue
        if key in ("annualImportKwh", "annualExportKwh") and value is not None:
            valid = type(value) is int and 0 <= value <= MAX_ANNUAL_KWH
        else:
            valid = any(type(value) is type(choice) and value == choice for choice, *_ in options or ())
        if valid:
            answers[key] = value
        else:
            invalid.append(key)

    for key in OPTIONAL_BOOLEANS:
        if key in profile:
            if type(profile[key]) is bool:
                answers[key] = profile[key]
            else:
                invalid.append(key)

    if "minScore" in profile:
        score = profile["minScore"]
        if type(score) in (float, int) and 0 <= score <= 100 and isfinite(score):
            answers["minScore"] = score
        else:
            invalid.append("minScore")

    if "eligibility" in profile:
        eligibility = profile["eligibility"]
        if isinstance(eligibility, dict) and len(eligibility) <= MAX_ELIGIBILITY_ANSWERS and all(
            ELIGIBILITY_ID.fullmatch(key) and type(value) is bool for key, value in eligibility.items()
        ):
            answers["eligibility"] = dict(eligibility)
        else:
            invalid.append("eligibility")

    known = {question[0] for question in QUESTIONS} | set(OPTIONAL_BOOLEANS) | {"minScore", "eligibility"}
    if profile.keys() - known:
        invalid.append("unknown_field")
    return answers, invalid


def next_question(answers, english=False):
    """Return the earliest missing answer and its localized prompt, if any."""
    for key, da, en, options, help_da, help_en in QUESTIONS:
        if key in answers or (key == "annualExportKwh" and answers.get("sellSolar") is not True):
            continue
        question = {
            "field": key,
            "question": en if english else da,
            "options": [
                {"value": value, "label": label_en if english else label_da}
                for value, label_da, label_en in options or ()
            ],
        }
        help_text = help_en if english else help_da
        if help_text:
            question["help"] = help_text
        return question
    return None
