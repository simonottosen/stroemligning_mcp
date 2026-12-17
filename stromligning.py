"""Read and normalize the Strømligning comparison catalogue."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
import json
from urllib.parse import urlsplit

import httpx

CATALOGUE_URL = "https://stromligning.dk/api/companies"


class UpstreamError(Exception):
    def __init__(self, code: str, reset_at: str | None = None):
        super().__init__(code)
        self.code = code
        self.reset_at = reset_at


def safe_link(value):
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
        if url.scheme in ("https", "http") and url.hostname and url.username is None:
            return value
    except ValueError:
        pass
    return None


def normalize_catalogue(companies):
    """Preserve native agreement terms and calculated fields with supplier metadata."""
    if not isinstance(companies, list) or not companies:
        raise UpstreamError("incomplete_data")
    offers = []
    for company in companies:
        if not isinstance(company, dict) or not isinstance(company.get("products"), list):
            raise UpstreamError("incomplete_data")
        if not company["products"] or company.get("hidden") or company.get("disabled"):
            continue
        supplier_id = company.get("_id") or company.get("slug")
        supplier_name = company.get("name")
        if not all(isinstance(value, str) and value for value in (supplier_id, supplier_name)):
            raise UpstreamError("incomplete_data")
        supplier_link = safe_link(company.get("link"))
        certified = company.get("verified")
        for product in company["products"]:
            if not isinstance(product, dict):
                raise UpstreamError("incomplete_data")
            if product.get("productType") not in ("variable", "fixed", "production"):
                continue
            if not all(isinstance(product.get(field), str) and product[field] for field in ("id", "name")):
                raise UpstreamError("incomplete_data")
            offers.append({
                **product,
                "supplierId": supplier_id,
                "supplierName": supplier_name,
                "supplierLink": supplier_link,
                "link": safe_link(product.get("link")) or supplier_link,
                "score": company.get("complianceScore"),
                "certified": certified if isinstance(certified, bool) else None,
            })
    if not offers:
        raise UpstreamError("incomplete_data")
    return offers


def rate_limit_reset(headers):
    for name in ("retry-after", "ratelimit-reset"):
        value = headers.get(name, "")
        if value.isascii() and value.isdigit() and len(value) <= 8:
            reset = datetime.now(timezone.utc) + timedelta(seconds=int(value))
            return reset.isoformat(timespec="seconds")
        if name == "retry-after" and value:
            try:
                reset = parsedate_to_datetime(value)
                if reset.tzinfo:
                    return reset.astimezone(timezone.utc).isoformat(timespec="seconds")
            except (TypeError, ValueError, OverflowError):
                continue
    return None


async def fetch_offers(profile, key):
    """Fetch once with the credential that passed this request's HTTP boundary."""
    params = {
        "yearlyConsumption": profile["annualImportKwh"],
        "region": profile["region"],
        "periodMonths": 12,
        "meteringPoints": 1,
    }
    if profile["sellSolar"]:
        params["includeProduction"] = "true"
    headers = {"Accept": "application/json", "Authorization": f"Bearer {key}"}
    # The catalogue accepts anonymous requests but explicitly rejects invalid Bearer keys.
    # Always send the credential, with no redirects or anonymous fallback.
    try:
        async with asyncio.timeout(12):
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(8, connect=3), follow_redirects=False, trust_env=False
            ) as client:
                response = await client.get(CATALOGUE_URL, params=params, headers=headers)
    except (httpx.RequestError, TimeoutError):
        raise UpstreamError("upstream_unavailable") from None
    if response.status_code in (401, 403):
        raise UpstreamError("invalid_key")
    if response.status_code == 429:
        raise UpstreamError("rate_limited", rate_limit_reset(response.headers))
    if response.status_code != 200:
        raise UpstreamError("upstream_unavailable")
    try:
        companies = json.loads(response.content, parse_float=Decimal, parse_constant=Decimal)
    except (ValueError, RecursionError):
        raise UpstreamError("incomplete_data") from None
    return normalize_catalogue(companies)
