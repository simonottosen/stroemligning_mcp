import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import unittest
from unittest.mock import patch

import httpx

from compare import compare
from stromligning import UpstreamError, fetch_offers, normalize_catalogue

FIXTURES = Path(__file__).parent / "fixtures"
SNAPSHOT = datetime(2026, 12, 17, tzinfo=timezone.utc)
PROFILE = {
    "annualImportKwh": 2300,
    "region": "DK1",
    "payment": "consumption",
    "priceType": "variable",
    "includeIntro": False,
    "includeDiscounts": False,
    "sellSolar": False,
    "minScore": 80,
}


class CatalogueTests(unittest.IsolatedAsyncioTestCase):
    async def test_upstream_request_does_not_log_profile_or_key(self):
        with self.assertNoLogs(level="INFO"):
            with self.assertRaises(UpstreamError):
                await self.mock_fetch(PROFILE, lambda request: httpx.Response(401))

    async def test_oversized_catalogue_is_rejected(self):
        with patch("stromligning.MAX_CATALOGUE_BYTES", 3):
            with self.assertRaises(UpstreamError) as error:
                await self.mock_fetch(PROFILE, lambda request: httpx.Response(200, content=b"[123]"))
        self.assertEqual(error.exception.code, "incomplete_data")

    async def mock_fetch(self, profile, handler):
        client = httpx.AsyncClient
        transport = httpx.MockTransport(handler)
        with patch("stromligning.httpx.AsyncClient", side_effect=lambda **opts: client(transport=transport, **opts)):
            return await fetch_offers(profile, "personal-fixture-key")

    async def test_complete_comparison_requests_only_needed_profile_fields(self):
        requests = []

        def upstream(request):
            requests.append(request)
            sample = FIXTURES / f"{request.url.params['region'].lower()}.json"
            return httpx.Response(200, content=sample.read_bytes())

        offers = await self.mock_fetch(PROFILE, upstream)
        self.assertEqual(len(requests), 1)
        self.assertEqual(str(requests[0].url.copy_with(query=None)), "https://stromligning.dk/api/companies")
        self.assertEqual(dict(requests[0].url.params), {
            "yearlyConsumption": "2300", "periodMonths": "12", "meteringPoints": "1", "region": "DK1",
        })
        self.assertEqual(requests[0].headers["Authorization"], "Bearer personal-fixture-key")
        ok = next(offer for offer in offers if offer["id"] == "ok_el_lav")
        self.assertEqual(ok["totalCost"], Decimal("402.40"))
        groups = compare(PROFILE, offers, as_of=SNAPSHOT)["groups"]
        self.assertEqual(
            [row["comparableCostDkk"] for row in groups[0]["confirmed"]],
            [212.30, 231.48, 300.00],
        )

        dk2 = {**PROFILE, "region": "DK2", "sellSolar": True, "annualExportKwh": 2000, "priceType": "both"}
        dk2_offers = await self.mock_fetch(dk2, upstream)
        self.assertEqual(requests[1].url.params["includeProduction"], "true")
        self.assertNotIn("annualExportKwh", requests[1].url.params)
        fixed = compare({**dk2, "sellSolar": False}, dk2_offers, as_of=SNAPSHOT)["groups"][1]
        self.assertEqual(
            [row["comparableCostDkk"] for row in fixed["confirmed"]],
            [4088.93, 4125.98, 4128.40],
        )

    async def test_redirect_is_never_followed_and_errors_are_distinct(self):
        for status, headers, content, expected in (
            (302, {"location": "https://example.com"}, b"", "upstream_unavailable"),
            (401, {}, b"", "invalid_key"),
            (429, {"ratelimit-reset": "20"}, b"", "rate_limited"),
            (200, {}, b'{"error":"unavailable"}', "incomplete_data"),
        ):
            with self.subTest(status=status):
                requests = []

                def upstream(request):
                    requests.append(request)
                    return httpx.Response(status, headers=headers, content=content)

                with self.assertRaises(UpstreamError) as error:
                    await self.mock_fetch(PROFILE, upstream)
                self.assertEqual(error.exception.code, expected)
                if status == 429:
                    self.assertIsNotNone(datetime.fromisoformat(error.exception.reset_at).tzinfo)
                self.assertEqual(len(requests), 1)

    def test_promotions_keep_catalogue_quote_and_contingent_cost_separate(self):
        offers = normalize_catalogue(json.loads((FIXTURES / "dk1.json").read_text(), parse_float=Decimal))
        group = compare({**PROFILE, "includeIntro": True}, offers, as_of=SNAPSHOT)["groups"][0]
        ok, go = group["conditional"][:2]
        self.assertEqual(ok["catalogueFirstYearCostDkk"], 3.00)
        self.assertEqual(go["catalogueFirstYearCostDkk"], 20.50)
        self.assertEqual(go["comparableCostDkk"], 520.50)
        self.assertEqual(group["confirmed"][0]["comparableCostDkk"], 72.00)

    def test_solar_export_fees_change_the_variable_ranking(self):
        offers = normalize_catalogue(json.loads((FIXTURES / "dk1.json").read_text(), parse_float=Decimal))
        solar = {**PROFILE, "sellSolar": True, "annualExportKwh": 2000}
        group = compare(solar, offers, as_of=SNAPSHOT)["groups"][0]
        self.assertTrue(group["rankingIncludesSolar"])
        self.assertEqual(
            [row["comparableCostDkk"] for row in group["confirmed"]],
            [398.48, 454.00, 457.00],
        )
