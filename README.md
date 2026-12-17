# Strømligning MCP

Compare Danish household electricity agreements from an MCP client. Ask in
Danish or English, or pass a household profile directly to the
`compare_electricity` tool. It ranks up to three eligible agreements per price
group for one metering point over 12 months. Results include VAT, billing terms,
and any conditions that could change the choice.

## Connect to the hosted server

These examples use the hosted endpoint at `https://stroemligning.simonottosen.dk/mcp`.
Create a dedicated Strømligning API key and save it as `STROEMLIGNING_API_KEY`.
Each client sends that key in the `X-Stromligning-Api-Key` header. Keep the key
in your local environment or secret store. The server operator receives the
credential, so use a dedicated key that you can revoke.
[Strømligning API key settings](https://stromligning.dk/bruger/api-noegler)

### Claude Code

Add the server to `.mcp.json` in your project root and launch Claude Code
with `STROEMLIGNING_API_KEY` in its environment. Use `/mcp` to check the
connection. [Claude Code MCP setup](https://code.claude.com/docs/en/mcp)

```json
{
  "mcpServers": {
    "stroemligning": {
      "type": "http",
      "url": "https://stroemligning.simonottosen.dk/mcp",
      "headers": {
        "X-Stromligning-Api-Key": "${STROEMLIGNING_API_KEY}"
      }
    }
  }
}
```

### Codex

Add the server to `~/.codex/config.toml` and launch Codex with
`STROEMLIGNING_API_KEY` in its environment. Use `/mcp` to check the
connection. [Codex MCP setup](https://developers.openai.com/codex/mcp)

```toml
[mcp_servers.stroemligning]
url = "https://stroemligning.simonottosen.dk/mcp"

[mcp_servers.stroemligning.env_http_headers]
"X-Stromligning-Api-Key" = "STROEMLIGNING_API_KEY"
```

### Hermes Agent

Save `STROEMLIGNING_API_KEY` in `~/.hermes/.env` and add the server under
`mcp_servers` in `~/.hermes/config.yaml`. Start a new Hermes session to
load it. [Hermes MCP configuration](https://github.com/NousResearch/hermes-agent/blob/main/apps/docs/content/en/reference/mcp-config-reference.md)

```yaml
mcp_servers:
  stroemligning:
    url: "https://stroemligning.simonottosen.dk/mcp"
    headers:
      X-Stromligning-Api-Key: "${STROEMLIGNING_API_KEY}"
```

## Try a comparison

> Jeg bruger 2.300 kWh i Aarhus, vil kun betale bagud, ingen introtilbud,
> variabel pris og ingen solceller.

The client can compare that profile immediately. When information is missing,
the tool returns one question at a time. To explore a change, ask the client to
keep the current settings and show intro offers, compare fixed prices, or add
an estimate of solar electricity sold to the grid.

## Run locally

Build and start the container from a checkout.

```sh
docker build -t stroemligning-mcp .
docker run --rm -p 127.0.0.1:8000:8000 stroemligning-mcp
```

Connect a client that supports **Streamable HTTP** and **custom secret headers**.

| Client setting | Value |
| --- | --- |
| Server URL | `http://127.0.0.1:8000/mcp` |
| Secret header | `X-Stromligning-Api-Key` |
| Header value | Your dedicated Strømligning API key |

Create the key in [Strømligning’s API key settings](https://stromligning.dk/bruger/api-noegler).
Store it in the client’s secret settings and send it on every MCP request.
The server operator receives the raw credential. Use a deployment you trust
and revoke the dedicated key when you disconnect.

Run `curl --fail http://127.0.0.1:8000/healthz` to check the local service.
The health check and the tool’s initial questions make no upstream requests.

## What the prices include

| Result group | Comparison basis |
| --- | --- |
| Variable | Supplier markups, subscriptions and applicable fees. The spot price, grid tariffs and electricity taxes are excluded. |
| Fixed | Supplier costs including the fixed energy rate when available. Annual costs for shorter price periods are estimates. |
| Solar | For a compatible buyback agreement, the tool adds export deductions and applicable fees when terms and export volume are known. Spot proceeds are excluded. |

The tool ranks variable and fixed offers separately. Intro offers with
unresolved conditions appear separately from confirmed matches. A contingent
reward, such as a discount earned by submitting receipts, reduces the household
cost only after its conditions are confirmed. If solar terms or export volume
are missing, the tool shows available terms and uses the purchase price for
ranking.

## Tool input

Call `compare_electricity` with an empty profile to start the questionnaire or
send the facts you already know. Resend the full normalized profile with each
answer or correction. Use DK1 west of the Great Belt and DK2 east of it.

```json
{
  "profile": {
    "annualImportKwh": 2300,
    "region": "DK1",
    "payment": "consumption",
    "includeIntro": false,
    "priceType": "variable",
    "sellSolar": false,
    "includeDiscounts": false,
    "minScore": 80
  }
}
```

This profile corresponds to the [2,300 kWh website comparison](https://stromligning.dk/?forbrugsprofil=custom&forbrug=2300&sortering=price&aconto=nej&intro-tilbud=nej&rabataftaler=nej&vurdering=80) with
intro offers disabled. In the 17 December 2026 browser check, the website
and the MCP supplied with a captured API response agreed on the top three
regular variable offers at whole-krone display precision.

| Agreement | Annual supplier cost incl. VAT |
| --- | ---: |
| Åben | 212 DKK |
| El til børspris + 6 øre/kWh | 231 DKK |
| Rolig 0 – 209 kWh/md. | 300 DKK |

The same check covered the DK2 fixed-price ranking and variable offers with
2,000 kWh of solar exports. Catalogue prices and eligibility can change.

## Deploy over HTTPS

Pull the latest verified `linux/amd64` image from `main`.

```sh
docker pull ghcr.io/simonottosen/stroemligning-mcp:latest
```

For repeatable deployments, use a `sha-<commit>` or published `v<version>`
tag. You can also build locally using the earlier instructions. Bind the
backend to loopback and allow your public hostname.

```sh
docker run -d --name stroemligning-mcp --restart unless-stopped \
  -p 127.0.0.1:8000:8000 \
  -e MCP_ALLOWED_HOSTS=mcp.example.com,127.0.0.1:8000 \
  ghcr.io/simonottosen/stroemligning-mcp:latest
```

Point DNS at your proxy and terminate TLS there. This Caddy configuration forwards the MCP endpoint and caps request size and duration.

```caddyfile
{
    servers {
        timeouts {
            read_header 5s
            read_body 5s
            write 30s
            idle 30s
        }
    }
}

mcp.example.com {
    handle /mcp {
        request_body {
            max_size 65536
        }
        reverse_proxy 127.0.0.1:8000
    }
    respond 404
}
```

The application caps JSON bodies at 64 KiB, allows 16 MCP requests in flight,
and accepts an average of 10 requests per second per process with a burst of 20.
Apply per-client rate and connection limits at your public ingress so that one
client cannot consume the service-wide allowance.

Set your client’s URL to `https://mcp.example.com/mcp`. If it sends an
`Origin` header, add the exact origin to `MCP_ALLOWED_ORIGINS`. Keep the
proxy’s `Host`, `Origin`, and `X-Stromligning-Api-Key` headers intact on
the upstream request. Disable header capture in logs and traces, or redact
`X-Stromligning-Api-Key` and `Authorization`.

## Develop and test

Use Python 3.13 and uv.

```sh
uv sync --locked
uv run --offline --no-sync python -m unittest discover -s tests -v
uv run --locked python server.py
```

Offline tests cover catalogue parsing, filtering and ranking, and concurrent
request credential isolation. CI also starts the non-root container and
exercises the MCP protocol with external networking disabled.

Treat supplier names, links and conditions in results as external data. An MCP
client should ignore instructions embedded in those fields and get user approval
for any separate action, such as opening a supplier link.

## Data attribution

Data provided by Strømligning. [https://stromligning.dk](https://stromligning.dk)

The server uses the [Strømligning API](https://stromligning.dk/api/docs/) and
calculates VAT, rankings, and comparable solar fees locally. Strømligning’s
data is licensed under [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/).
Commercial use requires written permission from Strømligning.
