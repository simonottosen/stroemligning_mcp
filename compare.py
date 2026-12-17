"""Pure eligibility, pricing and ranking for Strømligning catalogue rows."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re


VAT = Decimal("1.25")
ATTRIBUTION = "Data provided by Strømligning. [https://stromligning.dk](https://stromligning.dk)"
LICENSE = "https://creativecommons.org/licenses/by-nc/4.0/"
HIDDEN_FLAGS = ("hidden", "disabled", "existingCustomersOnly", "liveViewOnly", "excludeInComparison")
DANISH_MONTHS = (
    "januar", "februar", "marts", "april", "maj", "juni",
    "juli", "august", "september", "oktober", "november", "december",
)


def number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def display(value, places="0.01"):
    return None if value is None else float(value.quantize(Decimal(places), rounding=ROUND_HALF_UP))


def gross(value):
    amount = number(value)
    return amount * VAT if amount is not None else None


def visible(row, profile):
    if any(row.get(flag) for flag in HIDDEN_FLAGS):
        return False
    if row.get("region") and row["region"] != profile["region"]:
        return False
    if row.get("regions") and profile["region"] not in row["regions"]:
        return False
    low = number(row.get("minConsumption"))
    high = number(row.get("maxConsumption"))
    annual = profile["annualImportKwh"]
    return (low is None or annual >= low) and (high is None or annual <= high)


def offer_text(row, *fields):
    return " ".join(str(row[field]) for field in fields if row.get(field)).strip()


def expiry_date(text):
    month_pattern = "|".join(DANISH_MONTHS)
    match = re.search(
        rf"(?:senest|til og med|gælder indtil|til)\s+(\d{{1,2}})\.\s*({month_pattern})\s+(\d{{4}})",
        text.lower(),
    )
    if match is None:
        return None
    day, month, year = match.groups()
    try:
        return datetime(int(year), DANISH_MONTHS.index(month) + 1, int(day)).date()
    except ValueError:
        return None


def conditions_for(row, contingent):
    product_id = row["id"]
    conditions = []
    discount = row.get("discountAgreement")
    if discount:
        label = row.get("discountConditions") or "Vilkårene for rabataftalen skal bekræftes."
        conditions.append((f"{product_id}:discount", label))
    # Catalogue text is free-form. Require confirmation for recognizable restrictions
    # without promoting ordinary product descriptions to eligibility requirements.
    text = offer_text(row, "remarks", "introductoryOfferConditions")
    if re.search(r"nye (?:private )?(?:el|privat)?kunder|ikke har haft el|ikke har været kunde", text, re.I):
        conditions.append((f"{product_id}:customerHistory", text))
    elif re.search(r"forudsætter|kræver medlemskab|gælder kun", text, re.I):
        conditions.append((f"{product_id}:terms", text))
    if contingent:
        conditions.append((f"{product_id}:reward", "; ".join(reward["condition"] for reward in contingent)))
    for fee in row.get("fees", []):
        if (
            fee.get("feeType") == "payment"
            and fee.get("includedInTotalCost") is True
            and "kan ikke vælges ved tilmelding" in str(fee.get("conditions", "")).casefold()
        ):
            conditions.append((
                f"{product_id}:paymentFee",
                f"Prisen er beregnet med {fee.get('name', 'en betalingsform')}, som ikke kan vælges ved tilmelding. "
                "Bekræft de faktiske betalingsgebyrer hos selskabet.",
            ))
            break
    return conditions


def qualification_reason(row, profile, now):
    if not visible(row, profile) or not active_on(row, now, profile["region"]):
        return "availability"
    payment = row.get("paymentType")
    if payment not in {"consumption", "advance"}:
        return "unverifiedPayment"
    if profile["payment"] == "consumption" and payment != "consumption":
        return "payment"
    if profile["payment"] == "consumption" and re.search(
        r"(?:første|indledende).{0,55}aconto",
        offer_text(row, "paymentConditions", "remarks"),
        re.I,
    ):
        return "payment"
    if not profile["includeIntro"] and row.get("introductoryOffer"):
        return "introductoryOffer"
    if not profile.get("includeDiscounts", False) and row.get("discountAgreement"):
        return "discountAgreement"
    if "certification" in profile:
        if row.get("certified") is None:
            return "unverifiedCertification"
        if row["certified"] != profile["certification"]:
            return "certification"
    if profile.get("minScore") is not None:
        score = number(row.get("score"))
        if score is None:
            return "unverifiedScore"
        if score < number(profile["minScore"]):
            return "minScore"
    if "guaranteesOfOrigin" in profile:
        guaranteed, _ = guarantee_status(row, now, profile["region"])
        if guaranteed is None:
            return "unverifiedGuaranteesOfOrigin"
        if guaranteed != profile["guaranteesOfOrigin"]:
            return "guaranteesOfOrigin"
    if row.get("introductoryOffer") or row.get("discountAgreement"):
        expiry = expiry_date(offer_text(row, "introductoryOfferConditions", "remarks"))
        if expiry and expiry < now.date():
            return "availability"
    return None


def active_on(row, now, region):
    if row.get("enabled") is False or row.get("region") not in {None, region}:
        return False
    for field in ("fromDate", "toDate"):
        if row.get(field):
            try:
                bound = datetime.fromisoformat(row[field].replace("Z", "+00:00"))
                if bound.tzinfo is None:
                    bound = bound.replace(tzinfo=timezone.utc)
            except (ValueError, AttributeError):
                return False
            if (field == "fromDate" and now < bound) or (field == "toDate" and now >= bound):
                return False
    return True


def guarantee_status(row, now, region):
    if isinstance(row.get("guaranteesOfOrigin"), bool):
        return row["guaranteesOfOrigin"], None
    # An energy declaration alone does not establish a guarantee. A supplier's
    # explicit statement in a price term can establish a positive match.
    for price in row.get("prices", []):
        if active_on(price, now, region):
            terms = str(price.get("conditions") or "")
            if re.search(
                r"certifikater \(oprindelsesgarantier\)|inkluderer.{0,70}oprindelsesgarantier|"
                r"prisen for oprindelsesgarantier",
                terms,
                re.I,
            ):
                return True, terms
    return None, None


def recurring_cost(row, profile, now):
    """Use only the selected product's explicit open-ended post-intro rows."""
    if row["productType"] != "variable":
        return None, None
    prices = [part for part in row.get("prices", []) if active_on(part, now, profile["region"])]
    fees = [part for part in row.get("fees", []) if part.get("includedInTotalCost") is True]
    terms = [number(part.get("fromPeriodMonths")) for part in prices + fees]
    starts = [term for term in terms if term is not None and term > 0]
    if not starts:
        return None, None
    month = max(starts)
    rates = [
        part for part in prices if not part.get("variable")
        and (number(part.get("toPeriodMonths")) is None or number(part["toPeriodMonths"]) > month)
    ]
    ongoing_fees = [
        part for part in fees if part.get("feeType") != "creation"
        and (number(part.get("toPeriodMonths")) is None or number(part["toPeriodMonths"]) > month)
    ]
    if any(part.get("toDate") or part.get("conditions") for part in rates + ongoing_fees):
        return int(month), None
    amounts = [number(part.get("amount")) for part in rates]
    annual_fees = [(number(part.get("amount")), number(part.get("paymentsPerYear"))) for part in ongoing_fees]
    if any(amount is None for amount in amounts) or any(
        amount is None or count is None for amount, count in annual_fees
    ):
        return int(month), None
    total = sum(amounts) * profile["annualImportKwh"] + sum(amount * count for amount, count in annual_fees)
    return int(month), total * VAT


def contingent_rewards(row):
    rewards = []
    for fee in row.get("fees", []):
        amount = gross(fee.get("cost"))
        if fee.get("includedInTotalCost") and fee.get("conditions") and amount is not None and amount < 0:
            rewards.append({"name": fee.get("name"), "amount": -amount, "condition": fee["conditions"]})
    return rewards


def production_terms(row, profile, now):
    prices = [part for part in row.get("prices", []) if active_on(part, now, profile["region"])]
    deductions = [part for part in prices if str(part.get("name", "")).casefold() == "fradrag"]
    deduction = None
    if len(deductions) == 1:
        part = deductions[0]
        amount = number(part.get("amount"))
        if amount == 0:
            deduction = amount
        elif amount is not None and amount > 0:
            if "momsfrit" in str(part.get("conditions", "")).casefold():
                deduction = amount
            # The comparison site applies ordinary consumer VAT both to D01
            # deductions and to deductions without an explicit class.
            elif part.get("vatClass") in {None, "D01"}:
                deduction = amount * VAT
    fees = [fee for fee in row.get("fees", []) if active_on(fee, now, profile["region"])]
    annual = Decimal(0) if fees else None
    for fee in fees:
        amount = gross(fee.get("amount"))
        count = number(fee.get("paymentsPerYear"))
        if fee.get("feeType") == "creation" and count is None:
            count = Decimal(1)
        if amount is None or count is None or fee.get("conditions") or fee.get("toDate"):
            annual = None
            break
        annual += amount * count
    spec = row["production"]
    spot = any(part.get("variable") for part in prices)
    has_limits = any(
        any(word in key.casefold() for word in ("floor", "ceiling", "minimum", "maximum"))
        for part in [spec, *prices] for key in part
    )
    if has_limits or row.get("remarks"):
        spot = False
    return {
        "product": row.get("name"),
        "productId": row["id"],
        "link": row.get("link"),
        "requiresConsumptionAgreement": spec["requiresConsumptionAgreement"],
        "deductionDkkPerKwh": display(deduction, "0.00001"),
        "annualFeesDkk": display(annual),
        "terms": offer_text(row, "remarks") or None,
    }, deduction, annual, spot


def production_pairs(row, production, profile, now):
    for candidate in production.get(row.get("supplierId"), ()):
        spec = candidate.get("production") or {}
        if not isinstance(spec.get("requiresConsumptionAgreement"), bool):
            continue
        required = spec.get("requiredProductIds")
        if required and row["id"] not in required:
            continue
        yield production_terms(candidate, profile, now)


def rank_key(offer):
    return offer["_comparable"], offer["supplier"].casefold(), offer["productId"]


def format_offer(offer, rank=None):
    output = {key: value for key, value in offer.items() if not key.startswith("_")}
    output["purchaseCostDkk"] = display(offer["_purchase"])
    output["comparableCostDkk"] = display(offer["_comparable"])
    if rank is not None:
        output["rank"] = rank
    return output


def compare(profile, offers, *, as_of=None):
    """Return one or two groups for a completed profile and normalized offers."""
    now = as_of or datetime.now(timezone.utc)
    offers = list(offers)
    production = defaultdict(list)
    if profile["sellSolar"]:
        for row in offers:
            if (
                row["productType"] == "production"
                and row.get("supplierId")
                and visible(row, profile)
                and active_on(row, now, profile["region"])
            ):
                production[row["supplierId"]].append(row)
    kinds = ("variable", "fixed") if profile["priceType"] == "both" else (profile["priceType"],)
    groups = [rank_group(kind, profile, offers, production, now) for kind in kinds]
    return {
        "status": "results",
        "preferences": dict(profile),
        "periodMonths": 12,
        "timestamp": now.isoformat(),
        "groups": groups,
        "caveats": [
            "Beløb vises i DKK inkl. moms. MCP-serveren beregner moms, rangering og eventuelle salgsgebyrer.",
            "Én adresse og 12 måneders forventet køb fra elnettet.",
        ],
        "attribution": ATTRIBUTION,
        "license": LICENSE,
    }


def rank_group(kind, profile, offers, production, now):
    excluded = Counter()
    candidates = []
    for row in offers:
        if row["productType"] != kind:
            continue
        reason = qualification_reason(row, profile, now)
        if reason:
            excluded[reason] += 1
            continue
        quoted = gross(row.get("totalCost"))
        if quoted is None:
            excluded["unavailableCost"] += 1
            continue
        pairs = list(production_pairs(row, production, profile, now)) if profile["sellSolar"] else []
        if profile["sellSolar"] and not pairs:
            excluded["noVerifiedBuyback"] += 1
            continue
        rewards = contingent_rewards(row)
        checks = conditions_for(row, rewards)
        evidence = profile.get("eligibility", {})
        if any(evidence.get(key) is False for key, _ in checks if not key.endswith(":reward")):
            excluded["ineligible"] += 1
            continue
        unresolved = [(key, label) for key, label in checks if evidence.get(key) is None]
        reward_unconfirmed = rewards and evidence.get(f"{row['id']}:reward") is not True
        purchase = quoted + sum(reward["amount"] for reward in rewards) if reward_unconfirmed else quoted
        intro = bool(row.get("introductoryOffer"))
        months, recurring = recurring_cost(row, profile, now) if intro else (None, None)
        expiry = expiry_date(offer_text(row, "introductoryOfferConditions", "remarks")) if intro else None
        duration = number(row.get("durationMonths"))
        annualized = kind == "fixed" and (duration is None or duration < 12)
        rate = gross(row.get("fixedPrice")) if kind == "fixed" else gross(row.get("consumptionSurcharge"))
        fee_cost = gross(row.get("feeCost"))
        guarantees, guarantee_terms = guarantee_status(row, now, profile["region"])
        offer = {
            "supplier": row.get("supplierName") or "",
            "product": row.get("name"),
            "productId": row["id"],
            "link": row.get("link") or row.get("supplierLink"),
            "payment": row.get("paymentType"),
            "paymentFrequency": row.get("paymentFrequency"),
            "paymentTerms": row.get("paymentConditions"),
            "paymentAdvancePeriodMonths": row.get("paymentAdvancePeriodMonths"),
            "includedPaymentMethods": [
                fee.get("name") for fee in row.get("fees", [])
                if fee.get("feeType") == "payment" and fee.get("includedInTotalCost") is True
            ],
            "bindingPeriod": row.get("bindingPeriod"),
            "cancellationTerms": row.get("cancellationTerms") or row.get("cancellationPeriod"),
            "terms": row.get("remarks"),
            "updated": row.get("updated"),
            "score": row.get("score"),
            "certified": row.get("certified"),
            "guaranteesOfOrigin": guarantees,
            "guaranteeTerms": guarantee_terms,
            "warning": "Strømligning markerer aftalen som ubekræftet." if row.get("unverified") else None,
            "conditions": [{"id": key, "text": label} for key, label in unresolved],
            "discountAgreement": bool(row.get("discountAgreement")),
            "discountTerms": row.get("discountConditions"),
            "introductoryOffer": intro,
            "introTerms": row.get("introductoryOfferConditions"),
            "introExpiry": expiry.isoformat() if expiry else None,
            "introDurationMonths": months,
            "recurringAnnualCostDkk": display(recurring),
            "renewalTermsKnown": recurring is not None if intro else None,
            "catalogueFirstYearCostDkk": display(quoted),
            "contingentRewards": [
                {"name": reward["name"], "amountDkk": display(reward["amount"]), "condition": reward["condition"]}
                for reward in rewards
            ],
            "consumptionCostDkk": display(gross(row.get("consumptionCost"))),
            "feeCostDkk": display(fee_cost),
            "feeCostBeforeUnconfirmedRewardsDkk": display(fee_cost + purchase - quoted) if fee_cost is not None else None,
            "rateDkkPerKwh": display(rate, "0.00001"),
            "effectiveFixedRateDkkPerKwh": (
                display(purchase / profile["annualImportKwh"], "0.00001")
                if kind == "fixed" and profile["annualImportKwh"] else None
            ),
            "subscriptionMonthlyDkk": display(gross(row.get("subscriptionMonthly"))),
            "fixedDuration": row.get("duration"),
            "fixedDurationMonths": row.get("durationMonths"),
            "fixedPriceKind": row.get("fixedPriceKind"),
            "annualizedEstimate": annualized,
            "_purchase": purchase,
            "_comparable": purchase,
            "_potential": quoted if any(key.endswith(":reward") for key, _ in unresolved) else purchase,
            "_pairs": pairs,
        }
        candidates.append(offer)

    exports = profile.get("annualExportKwh")
    if profile["sellSolar"]:
        for offer in candidates:
            pairs = offer["_pairs"]
            priced = [
                (annual + deduction * exports, terms)
                for terms, deduction, annual, spot in pairs
                if spot and exports is not None and deduction is not None and annual is not None
            ]
            if priced:
                cost, terms = min(priced, key=lambda pair: (pair[0], pair[1]["productId"]))
                offer["buyback"] = {**terms, "comparableAnnualFeesDkk": display(cost)}
                offer["_solarCost"] = cost
            else:
                offer["buybackOptions"] = [terms for terms, _, _, _ in pairs]
    includes_solar = bool(candidates) and all("_solarCost" in offer for offer in candidates)
    if includes_solar:
        for offer in candidates:
            offer["_comparable"] += offer["_solarCost"]
            offer["_potential"] += offer["_solarCost"]

    candidates.sort(key=rank_key)
    confirmed = [offer for offer in candidates if not offer["conditions"]]
    conditional = sorted(
        (offer for offer in candidates if offer["conditions"]),
        key=lambda offer: (offer["_potential"], offer["supplier"].casefold(), offer["productId"]),
    )
    reference = next(
        (offer for offer in confirmed if not offer["introductoryOffer"] and not offer["discountAgreement"]),
        None,
    )
    if reference:
        for offer in candidates:
            if offer["introductoryOffer"]:
                offer["regularReferenceDkk"] = display(reference["_comparable"])
                offer["regularReferenceProductId"] = reference["productId"]
    base = (
        "Leverandøromkostninger ved køb. Spotpris, nettariffer og afgifter er udeladt."
        if kind == "variable" else
        "Købsomkostninger med fast energipris. Nettariffer og afgifter er udeladt."
    )
    caveats = []
    if kind == "fixed" and any(offer["annualizedEstimate"] for offer in candidates):
        caveats.append("En årspris for en kort eller ukendt prisperiode er et skøn. Prisen kan ændres ved periodens udløb.")
    if profile["sellSolar"]:
        if includes_solar:
            base += " Leverandørens gebyrer ved salg af overskudsstrøm er medregnet. Spotindtægten er udeladt."
        else:
            caveats.append("Rangeringen bruger kun købsprisen, fordi salgsmængden eller nogle salgsvilkår mangler.")
    if excluded["unverifiedGuaranteesOfOrigin"]:
        caveats.append("Kataloget bekræfter ikke oprindelsesgarantier for disse aftaler. Filteret er fastholdt.")
    if excluded["unverifiedCertification"]:
        caveats.append("Kataloget bekræfter ikke certificeringen for nogle aftaler. Filteret er fastholdt.")
    if excluded["unverifiedScore"]:
        caveats.append("Nogle aftaler mangler en verificerbar vurdering. Filteret er fastholdt.")
    if excluded["unavailableCost"]:
        caveats.append("Nogle kvalificerede aftaler mangler en beregnet årspris.")
    group = {
        "priceType": kind,
        "confirmed": [format_offer(offer, rank) for rank, offer in enumerate(confirmed[:3], 1)],
        "conditional": [format_offer(offer) for offer in conditional[:3]],
        "costBasis": base,
        "rankingIncludesSolar": includes_solar,
        "filterCounts": dict(excluded),
        "incompleteData": any(reason.startswith("unverified") or reason == "unavailableCost" for reason in excluded),
        "outcome": "matches" if confirmed else "conditional_only" if conditional else "no_matches",
        "caveats": caveats,
        "attribution": ATTRIBUTION,
        "license": LICENSE,
    }
    if conditional:
        leading = conditional[0]
        condition = leading["conditions"][0]
        if len(confirmed) < 3 or leading["_potential"] <= confirmed[2]["_comparable"]:
            group["nextQuestion"] = {
                "field": f"eligibility.{condition['id']}",
                "text": f"{leading['supplier']} – {leading['product']}. Kan du bekræfte dette vilkår? {condition['text']}",
                "options": [
                    {"value": True, "label": "Ja"},
                    {"value": False, "label": "Nej"},
                ],
            }
    if not confirmed and not conditional:
        group["nextQuestion"] = {
            "text": "Ingen aftaler opfylder de valgte filtre med de tilgængelige oplysninger. Vil du ændre et filter?",
            "options": [
                {"value": True, "label": "Ja"},
                {"value": False, "label": "Nej"},
            ],
        }
    return group
