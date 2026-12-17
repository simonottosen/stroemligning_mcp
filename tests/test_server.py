import asyncio
from contextlib import asynccontextmanager
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from server import KEY_HEADER, MAX_REQUEST_BYTES, create_app
from stromligning import UpstreamError


KEY_A = "fixture-token-for-household-a"
KEY_B = "fixture-token-for-household-b"
ACCEPT = {"accept": "application/json, text/event-stream"}
COMPLETE = {
    "annualImportKwh": 2300, "region": "DK1", "payment": "consumption",
    "includeIntro": False, "priceType": "variable", "sellSolar": False,
}


@asynccontextmanager
async def running_client():
    with patch.dict("os.environ", {"MCP_ALLOWED_HOSTS": "localhost:*,local.example", "MCP_ALLOWED_ORIGINS": "https://client.example"}):
        app = create_app()
    async with app.app.router.lifespan_context(app.app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000") as client:
            yield client


async def rpc(client, method, params, key=KEY_A):
    response = await client.post("/mcp", headers={**ACCEPT, KEY_HEADER: key}, json={
        "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
    })
    response.raise_for_status()
    return response.json()["result"]


async def tool_call(client, profile, key=KEY_A, language="da"):
    return await rpc(client, "tools/call", {
        "name": "compare_electricity", "arguments": {"profile": profile, "language": language},
    }, key)


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_streamed_body_limit_and_rate_limit(self):
        async def oversized_body():
            yield b" " * MAX_REQUEST_BYTES
            yield b" "

        headers = {**ACCEPT, KEY_HEADER: KEY_A, "content-type": "application/json"}
        async with running_client() as client:
            with patch("server.fetch_offers", new_callable=AsyncMock) as fetch:
                response = await client.post("/mcp", headers=headers, content=oversized_body())
                self.assertEqual(response.status_code, 413)
                self.assertEqual((await tool_call(client, {}))["structuredContent"]["status"], "needs_input")
                with patch("server.REQUEST_BURST", 0):
                    response = await client.post("/mcp", headers=headers, json={})
                self.assertEqual(response.status_code, 429)
                self.assertEqual(response.headers["retry-after"], "1")
                fetch.assert_not_awaited()

    async def test_household_inputs_are_bounded(self):
        async with running_client() as client:
            result = await tool_call(client, {
                **COMPLETE, "sellSolar": True,
                "annualImportKwh": 1_000_001, "annualExportKwh": 1_000_001,
                "eligibility": {f"product-{i}": True for i in range(65)},
            })
        self.assertEqual(
            result["structuredContent"]["invalidFields"], ["annualImportKwh", "annualExportKwh", "eligibility"],
        )

    async def test_health_and_mcp_boundary(self):
        async with running_client() as client:
            self.assertEqual((await client.get("/healthz")).json(), {"status": "ok"})
            for method in ("GET", "POST", "DELETE"):
                self.assertEqual((await client.request(method, "/mcp")).status_code, 401)
            rejected_key_headers = [
                [(KEY_HEADER, "")],
                [(KEY_HEADER, f"Bearer {KEY_A}")],
                [(KEY_HEADER, f"{KEY_A},{KEY_B}")],
                [(KEY_HEADER, KEY_A), (KEY_HEADER, KEY_B)],
                [("authorization", f"Bearer {KEY_A}")],
            ]
            for headers in rejected_key_headers:
                self.assertEqual((await client.post("/mcp", headers=headers)).status_code, 401)
            for host in ("attacker.example", "localhost:999999", "localhost:abc"):
                response = await client.post("/mcp", headers={KEY_HEADER: KEY_A, "host": host})
                self.assertEqual(response.json(), {"error": "invalid_host"})
            for origin in ("https://client.example.attacker.example", "null"):
                response = await client.post("/mcp", headers={KEY_HEADER: KEY_A, "origin": origin})
                self.assertEqual(response.status_code, 403)
            response = await client.get("/healthz", headers={"host": "local.example", "origin": "https://client.example"})
            self.assertEqual(response.status_code, 200)

    async def test_initialization_and_questions_do_not_call_upstream(self):
        async with running_client() as client:
            with patch("server.fetch_offers", new_callable=AsyncMock) as fetch:
                await rpc(client, "initialize", {
                    "protocolVersion": "2025-11-25", "capabilities": {},
                    "clientInfo": {"name": "offline-test", "version": "0"},
                })
                tools = (await rpc(client, "tools/list", {}))["tools"]
                self.assertEqual([tool["name"] for tool in tools], ["compare_electricity"])
                self.assertNotIn(KEY_HEADER, str(tools).lower())
                self.assertTrue(tools[0]["annotations"]["readOnlyHint"])
                result = await tool_call(client, {"region": "DK2", "annualImportKwh": 1200}, language="en-GB")
                structured = result["structuredContent"]
                self.assertEqual(structured["status"], "needs_input")
                self.assertEqual(structured["field"], "payment")
                self.assertEqual(structured["options"][0]["label"], "Actual usage only")
                self.assertEqual(structured["profile"]["region"], "DK2")
                result = await tool_call(client, {**COMPLETE, "sellSolar": True})
                self.assertEqual(result["structuredContent"]["field"], "annualExportKwh")
                result = await tool_call(client, {**COMPLETE, "annualImportKwh": True, "apiKey": KEY_A})
                self.assertTrue(result["isError"])
                self.assertEqual(result["structuredContent"]["invalidFields"], ["annualImportKwh", "unknown_field"])
                self.assertNotIn(KEY_A, str(result))
                fetch.assert_not_awaited()

    async def test_concurrent_users_keep_request_keys_and_profiles_separate(self):
        observed = {}
        both_started = asyncio.Event()

        async def fetch(profile, key):
            observed[profile["region"]] = key
            if len(observed) == 2:
                both_started.set()
            await asyncio.wait_for(both_started.wait(), timeout=3)
            return []

        second = {**COMPLETE, "region": "DK2", "priceType": "both", "sellSolar": True, "annualExportKwh": None}
        async with running_client() as client:
            with patch("server.fetch_offers", side_effect=fetch), patch("server.compare", return_value={"groups": []}):
                result_a, result_b = await asyncio.gather(
                    tool_call(client, {**COMPLETE, "annualExportKwh": 123}, key=KEY_A),
                    tool_call(client, second, key=KEY_B),
                )
        self.assertEqual(observed, {"DK1": KEY_A, "DK2": KEY_B})
        self.assertEqual(result_a["structuredContent"]["profile"], COMPLETE)
        self.assertEqual(result_b["structuredContent"]["profile"], second)
        for result in (result_a, result_b):
            self.assertFalse(result["isError"])
            self.assertEqual(result["structuredContent"]["status"], "results")
            self.assertNotIn(KEY_A, str(result))
            self.assertNotIn(KEY_B, str(result))

    async def test_result_summarizes_supplier_prices_and_attribution(self):
        comparison = {"groups": [{
            "priceType": "variable", "conditional": [], "confirmed": [
                {"supplier": "OK", "product": "OK El Lavt Forbrug", "comparableCostDkk": "503.00"},
            ],
        }]}
        async with running_client() as client:
            with patch("server.fetch_offers", return_value=[]), patch("server.compare", return_value=comparison):
                result = await tool_call(client, COMPLETE)
        self.assertEqual(result["structuredContent"]["groups"], comparison["groups"])
        text = result["content"][0]["text"]
        self.assertIn("årlige leverandøromkostninger inkl. moms", text)
        self.assertIn("OK El Lavt Forbrug · 503,00 kr.", text)
        self.assertIn("Data provided by Strømligning. https://stromligning.dk", text)

    async def test_no_matches_and_upstream_errors_are_distinct(self):
        async with running_client() as client:
            with patch("server.fetch_offers", return_value=[]):
                result = await tool_call(client, COMPLETE)
            self.assertFalse(result["isError"])
            self.assertEqual(result["structuredContent"]["groups"][0]["outcome"], "no_matches")
            errors = (
                UpstreamError("invalid_key"),
                UpstreamError("upstream_unavailable"),
                UpstreamError("incomplete_data"),
                UpstreamError("rate_limited", "2026-12-17T14:00:00+00:00"),
            )
            for error in errors:
                with patch("server.fetch_offers", side_effect=error):
                    result = await tool_call(client, COMPLETE)
                self.assertTrue(result["isError"])
                self.assertEqual(result["structuredContent"]["code"], error.code)
                self.assertEqual(result["structuredContent"].get("resetAt"), error.reset_at)
                self.assertNotIn(KEY_A, str(result))
