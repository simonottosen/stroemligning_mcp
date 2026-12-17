# Strømligning MCP build plan

Build a read-only assistant for Danish households. Ask a few questions, recommend up to three eligible electricity agreements and explain what could change the choice. Start with one address and 12 months. A user supplies only their own [Strømligning API key](https://stromligning.dk/bruger/api-noegler) when configuring the connection.

## 1. Keep the server small

Use Python with the [official MCP SDK](https://py.sdk.modelcontextprotocol.io/run/), stateless Streamable HTTP at `/mcp`, one Docker container and one tool, `compare_electricity`. The chat client handles the conversation. The server validates answers, fetches data, calculates costs and ranks offers. No database, separate model, account system, scraping or switching contracts.

The tool accepts a partial profile. Return either `needs_input` with the next question, options and normalized answers, or `results` with the applied preferences, ranked groups, caveats, timestamp and attribution. The client resends the profile on each call. Describe this loop in the tool description. Skip answered questions and accept corrections. Only fetch the catalogue when the profile is ready.

## 2. Guide the household

Ask in the user's language, one question at a time. Use Danish by default.

| Field | Suggested wording | Decision |
|---|---|---|
| annualImportKwh | Hvor mange kWh køber du fra elnettet om året? | Accept an estimate. If unsure, offer to multiply a typical monthly figure by 12 and flag seasonality. |
| region | Bor du vest eller øst for Storebælt? | DK1 for Jutland and Funen, DK2 for Zealand, Lolland-Falster and Bornholm. No street address. |
| payment | Vil du kun betale efter forbrug, eller er aconto også i orden? | Actual use only or either. Explain that aconto means paying an estimate in advance. |
| includeIntro | Vil du se introtilbud, selv om prisen kan stige bagefter? | Yes or no. If unsure, start without and offer a comparison. |
| priceType | Vil du have variabel pris, fast pris eller se begge hver for sig? | Variable follows the market. Fixed locks the energy rate for a stated period. |
| sellSolar | Har du solceller, og vil du sælge overskudsstrøm til samme selskab? | Only require buyback if yes. |
| annualExportKwh | Hvor mange kWh sælger du til nettet om året? | Only if selling. Allow unknown. Keep exports separate from electricity purchased. |

Accept optional preferences for certification, minimum score, guarantees of origin and special discounts when volunteered. Apply only verified filters. Tell the user when a requested filter cannot be checked. Never silently relax it. Ask about membership, recent customer history or other conditions only when they affect a leading option.

## 3. Connect securely

- Publish one HTTPS URL. Support clients that can set a secret custom header, `X-Stromligning-Api-Key`, on every MCP request. Document this compatibility requirement. Never ask for a key in chat or expose it in tool arguments, URLs, logs, traces or errors.
- Require the header before processing MCP requests. Reject missing or malformed keys. The service receives the raw credential, so explain the trust boundary and recommend a separate revocable key for this connection. Use request-local headers only. Construct `Authorization: Bearer <key>` exclusively for the fixed Strømligning origin. Disable redirects. Never forward an MCP bearer token.
- Verify rejection of invalid keys during integration. Most Strømligning endpoints also allow anonymous access. If the catalogue accepts bogus keys, validate via the documented protected, read-only `GET /api/webhooks/metadata` before serving comparisons, after confirming valid personal keys work there. Discard its body. Never treat a public 200 as proof of identity. If validation is unavailable, fail closed for data access.
- Keep initialization and question collection free of upstream calls. Key presence gates the connection, validity gates results. Validate Host and Origin at the HTTP boundary. Use short timeouts and redact headers at the proxy too.

## 4. Fetch and rank

Use the [Strømligning API documentation](https://stromligning.dk/api/docs/) and [Swagger definition](https://stromligning.dk/api/docs/swagger-ui-init.js). Prefer one full request per completed comparison.

```http
GET https://stromligning.dk/api/companies?yearlyConsumption=2300&region=DK1&periodMonths=12&meteringPoints=1&includeProduction=true
```

Set `includeProduction` only for sellers. Avoid `lean`. The simpler `/api/recommendation` has a 25-result ceiling and lacks payment and buyback filters. Use it as a manual cross-check for simple profiles. The documented companies limit is 15 calls per key per 15 minutes. On 429 report the reset time when available. Distinguish invalid key, upstream outage, incomplete data and zero matches.

1. **Normalize.** Flatten company products while retaining supplier identity, product ID, link, terms and update date. Use the actual response to test fields missing from Swagger. Exclude hidden, disabled, existing-customer-only and live-view-only rows. Keep comparison-only rows. Check consumption bands, region, validity and special requirements. Treat ambiguous eligibility as conditional.
2. **Filter first.** Separate `variable`, `fixed` and `production`. For actual billing require confirmed `paymentType=consumption`. Allow `advance` when accepted. Verify any alternative payment terms and fees before counting them. Exclude `introductoryOffer` when declined. Keep `discountAgreement` distinct and require eligibility.
3. **Use calculated costs.** Start from `totalCost` for the requested period. Never add included fees or subtract a welcome bonus twice. Verify VAT and units per field against the website. At 2,300 kWh the sampled OK El Lavt Forbrug returned 402.40, matching the supplied 503 kr incl. VAT after multiplying by 1.25. Use this as a regression fixture. Verify fixed, discounted and production rows independently. Use decimal arithmetic and round only for display.
4. **Explain the basis.** Variable costs cover supplier markups, subscriptions and applicable fees. Exclude spot energy, grid charges and taxes from that comparison. Fixed prices can include energy. Show the rate, duration and reset terms. Label annualized short contracts as estimates and never declare a winner across incompatible groups.
5. **Handle promotions honestly.** Show first-year cost, expiry, conditions and recurring annual cost when supported by the terms. Compare with the best regular offer. Show contingent rewards separately until confirmed. If renewal terms are unknown, say so. Never infer them by matching names alone.
6. **Pair solar agreements.** Match production rows from the same supplier and check `production.requiresConsumptionAgreement` plus product-specific restrictions. For comparable spot-based buyback add annual export kWh × deduction in DKK/kWh plus applicable annual production fees to supplier costs. Verify fee waivers and VAT. Never double-count company `surplusProduction` and product rows. If exports or terms are unknown, show deduction and subscription separately and label ranking as purchase-only. Exclude spot proceeds from the fee comparison.
7. **Rank by lowest comparable cost** within each group. Break ties by supplier and product ID. Return up to three confirmed matches per group with supplier, plan, cost breakdown incl. VAT, billing, binding and cancellation terms, conditions, verified score or warnings when available, and a link. Show conditional options separately. If empty, explain the limiting filter and ask before changing it.

Place “Data provided by Strømligning. [https://stromligning.dk](https://stromligning.dk)” beside every result group. Identify local calculations and link the [CC BY-NC 4.0 licence](https://creativecommons.org/licenses/by-nc/4.0/). The API terms require written permission for commercial use. Send no personal details upstream.

## 5. Build and release in order

- [ ] **Prove the API contract.** Capture minimal sanitized fixtures for both areas, payment modes, a conditional intro, fixed duration and solar. Check key rejection and VAT before publishing prices.
- [x] **Implement the comparison core** in `compare.py` with pure filtering, pricing and ranking functions. Put HTTP and normalization in `stromligning.py`. Add fixture tests under `tests/`.
- [x] **Wire the tool** in `server.py`. Add the question loop and request-scoped key handling. Return structured data and a concise text summary. Test two concurrent users with different keys and verify no cross-user leakage.
- [x] **Package** with locked dependencies, a non-root Dockerfile and a .dockerignore excluding secrets. Listen on port 8000 behind TLS. Expose a local health check that never calls Strømligning.
- [x] **Automate** in `.github/workflows/image.yml`. On pull requests run offline tests, build and smoke-test the container without publishing. On trusted main pushes and version tags repeat checks and publish to `ghcr.io/<owner>/stroemligning-mcp` with commit and release tags. Use the GitHub token with package write access only in the publish job. No Strømligning key in CI.
- [ ] **Document deployment** in README with image pull and run commands, HTTPS proxy setup, client secret configuration, key revocation and an example conversation. Smoke-test the published image with a real client and a dedicated key.

The browser and offline contract checks use the 17 December 2026 catalogue snapshot. The live catalogue returned 401 for invalid bearer credentials. The valid-key check and deployment smoke test remain open until a dedicated credential and a published image are available. Deployment instructions are in README.md.

### Release check

Try “Jeg bruger 2.300 kWh i Aarhus, vil kun betale bagud, ingen introtilbud, variabel pris og ingen solceller.” Expect one comparison without repeat questions. Verify that every result qualifies and the summary clearly labels supplier costs. Then enable intro offers, switch to both price types and add solar exports. Verify that each change preserves unrelated preferences, that solar fees can change the order, and that absent data never becomes a zero price.
