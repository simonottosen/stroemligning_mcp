from datetime import datetime, timezone
from decimal import Decimal
import unittest

from compare import compare


NOW = datetime(2026, 12, 17, tzinfo=timezone.utc)
PROFILE = {
    "annualImportKwh": 2300,
    "region": "DK1",
    "payment": "consumption",
    "includeIntro": False,
    "priceType": "variable",
    "sellSolar": False,
}


def purchase(product_id, *, supplier="Supplier", total="402.40", **fields):
    return {
        "id": product_id,
        "name": product_id,
        "supplierName": supplier,
        "supplierId": supplier.lower(),
        "productType": "variable",
        "paymentType": "consumption",
        "totalCost": Decimal(total) if total is not None else None,
        **fields,
    }


def production(product_id, supplier, amount, fee, required=None, vat_class="D01"):
    return {
        "id": product_id,
        "name": product_id,
        "supplierId": supplier.lower(),
        "productType": "production",
        "production": {"requiresConsumptionAgreement": True, "requiredProductIds": required},
        "prices": [
            {"name": "Spotpris", "variable": True, "enabled": True},
            {"name": "Fradrag", "amount": amount, "vatClass": vat_class, "enabled": True},
        ],
        "fees": [{"name": "Abonnement", "amount": fee, "feeType": "subscription", "paymentsPerYear": 12}],
    }


class ComparisonTests(unittest.TestCase):
    def group(self, rows, **changes):
        return compare(PROFILE | changes, rows, as_of=NOW)["groups"][0]

    def test_vat_and_existing_fee_breakdown(self):
        offer = purchase("ok-el-lavt-forbrug", total="402.40", consumptionCost="114.40", feeCost="288")
        result = self.group([offer])["confirmed"][0]
        self.assertEqual(result["purchaseCostDkk"], 503)
        self.assertEqual(result["consumptionCostDkk"], 143)
        self.assertEqual(result["feeCostDkk"], 360)

    def test_filter_before_rank_and_break_ties_by_supplier_and_id(self):
        rows = [
            purchase("hidden", total="0", hidden=True),
            purchase("disabled", total="0", disabled=True),
            purchase("advance", total="0", paymentType="advance", additionalPaymentType="consumption"),
            purchase("mixed", total="0", remarks="Første regning er aconto og herefter bagud."),
            purchase("intro", total="0", introductoryOffer=True),
            purchase("discount", total="0", discountAgreement=True),
            purchase("live", total="0", liveViewOnly=True),
            purchase("existing", total="0", existingCustomersOnly=True),
            purchase("wrong-region", total="0", region="DK2"),
            purchase("out-of-band", total="0", minConsumption=2500),
            purchase("future", total=None),
            purchase("b", supplier="A", comparisonOnly=True),
            purchase("a", supplier="A"),
            purchase("a-z", supplier="Z"),
            purchase("z-z", supplier="Z"),
        ]
        group = self.group(rows)
        self.assertEqual([offer["productId"] for offer in group["confirmed"]], ["a", "b", "a-z"])
        self.assertTrue(group["incompleteData"])
        self.assertEqual(group["filterCounts"]["unavailableCost"], 1)

    def test_optional_filters_do_not_treat_missing_fields_as_matches(self):
        group = self.group(
            [
                purchase("missing", score=100, certified=True),
                purchase("low-score", score=60, certified=True, guaranteesOfOrigin=True),
                purchase("certified", score=80, certified=True, guaranteesOfOrigin=True),
            ],
            minScore=80, certification=True, guaranteesOfOrigin=True,
        )
        self.assertEqual([offer["productId"] for offer in group["confirmed"]], ["certified"])
        self.assertEqual(group["filterCounts"]["unverifiedGuaranteesOfOrigin"], 1)

    def test_explicit_supplier_terms_can_confirm_guarantees(self):
        explicit = purchase("guaranteed", prices=[{
            "enabled": True,
            "conditions": "Certifikater (oprindelsesgarantier) fra danske solceller og vindmøller.",
        }])
        declaration = purchase("declaration", energyDeclaration=True)
        group = self.group([declaration, explicit], guaranteesOfOrigin=True)
        self.assertEqual([offer["productId"] for offer in group["confirmed"]], ["guaranteed"])
        self.assertTrue(group["confirmed"][0]["guaranteesOfOrigin"])

    def test_unconfirmed_reward_is_separate_and_added_back_once(self):
        intro = purchase(
            "intro",
            total="16.40",
            introductoryOffer=True,
            introductoryOfferConditions="Op til 500 kr. mod kvitteringer. Bestil senest 31. december 2026.",
            remarks="Gælder nye private elkunder, der ikke har været kunde de sidste 6 måneder.",
            feeCost="-121.60",
            fees=[
                {"name": "Rabat", "includedInTotalCost": True, "cost": "-400", "conditions": "Kræver kvitteringer"},
            ],
        )
        regular = purchase("regular", total="169.84")
        group = self.group([intro, regular], includeIntro=True)
        quote = group["conditional"][0]
        self.assertEqual(quote["catalogueFirstYearCostDkk"], 20.50)
        self.assertEqual(quote["purchaseCostDkk"], 520.50)
        self.assertEqual(quote["feeCostBeforeUnconfirmedRewardsDkk"], 348)
        self.assertEqual(quote["regularReferenceDkk"], 212.30)
        self.assertEqual(quote["introExpiry"], "2026-12-31")
        self.assertEqual(group["nextQuestion"]["field"], "eligibility.intro:customerHistory")

        confirmed = self.group(
            [intro, regular], includeIntro=True,
            eligibility={"intro:customerHistory": True, "intro:reward": True},
        )
        self.assertEqual(confirmed["confirmed"][0]["purchaseCostDkk"], 20.50)
        self.assertEqual(confirmed["conditional"], [])

        rejected_reward = self.group(
            [intro, regular], includeIntro=True,
            eligibility={"intro:customerHistory": True, "intro:reward": False},
        )
        self.assertEqual(rejected_reward["confirmed"][1]["purchaseCostDkk"], 520.50)

    def test_intro_recurring_cost_uses_post_intro_terms(self):
        intro = purchase(
            "intro",
            introductoryOffer=True,
            prices=[
                {"name": "Spot", "variable": True},
                {"name": "Tillæg", "amount": 0, "toPeriodMonths": 6},
                {"name": "Tillæg", "amount": "0.072", "fromPeriodMonths": 6},
            ],
            fees=[
                {"name": "Abonnement", "amount": 0, "toPeriodMonths": 6, "includedInTotalCost": True},
                {"name": "Abonnement", "amount": "23.2", "fromPeriodMonths": 6,
                 "includedInTotalCost": True, "paymentsPerYear": 12},
            ],
        )
        result = self.group([intro], includeIntro=True)["confirmed"][0]
        self.assertEqual(result["introDurationMonths"], 6)
        self.assertEqual(result["recurringAnnualCostDkk"], 555)

    def test_fixed_rates_are_reported_in_a_separate_group(self):
        rows = [
            purchase("regular"),
            purchase("quarterly", total="3282.016", productType="fixed", fixedPrice="1.30592",
                     durationMonths=3, duration="Fast pris hvert kvartal", fixedPriceKind="period"),
        ]
        variable, fixed = compare(PROFILE | {"priceType": "both"}, rows, as_of=NOW)["groups"]
        self.assertEqual(variable["confirmed"][0]["productId"], "regular")
        self.assertEqual(fixed["confirmed"][0]["rateDkkPerKwh"], 1.6324)
        self.assertTrue(fixed["confirmed"][0]["annualizedEstimate"])

    def test_unavailable_payment_option_is_conditional(self):
        offer = purchase("alternative", fees=[{
            "name": "Betalingsservice", "feeType": "payment", "includedInTotalCost": True,
            "conditions": "Kan ikke vælges ved tilmelding",
        }])
        group = self.group([offer])
        self.assertEqual(group["confirmed"], [])
        self.assertEqual(group["conditional"][0]["conditions"][0]["id"], "alternative:paymentFee")

    def test_buyback_fees_can_change_the_order(self):
        rows = [
            purchase("a", supplier="A", total="100"),
            purchase("b", supplier="B", total="120"),
            production("restricted", "A", "0", "0", required=["ineligible"]),
            production("a-solar", "A", "0.05", "10", required=["a"]),
            production("b-solar", "B", "0.01", "0", vat_class=None),
        ]
        result = self.group(rows, sellSolar=True, annualExportKwh=1000)
        self.assertTrue(result["rankingIncludesSolar"])
        self.assertEqual([offer["productId"] for offer in result["confirmed"]], ["b", "a"])
        self.assertEqual(result["confirmed"][0]["buyback"]["comparableAnnualFeesDkk"], 12.50)
        self.assertEqual(result["confirmed"][1]["buyback"]["productId"], "a-solar")

        result = self.group(rows, sellSolar=True, annualExportKwh=None)
        self.assertFalse(result["rankingIncludesSolar"])
        self.assertEqual(result["confirmed"][0]["productId"], "a")
        terms = result["confirmed"][0]["buybackOptions"][0]
        self.assertEqual(terms["annualFeesDkk"], 150)
        self.assertEqual(terms["deductionDkkPerKwh"], 0.06250)

    def test_missing_buyback_terms_are_not_free(self):
        rows = [
            purchase("a", supplier="A", total="100"),
            production("a-solar", "A", "0.05", None),
        ]
        result = self.group(rows, sellSolar=True, annualExportKwh=1000)
        self.assertFalse(result["rankingIncludesSolar"])
        option = result["confirmed"][0]["buybackOptions"][0]
        self.assertIsNone(option["annualFeesDkk"])

    def test_no_matches_asks_before_relaxing_filters(self):
        group = self.group([purchase("advance", paymentType="advance")])
        self.assertEqual(group["outcome"], "no_matches")
        self.assertEqual(group["filterCounts"]["payment"], 1)
        self.assertIn("nextQuestion", group)
