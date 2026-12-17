"""Read and normalize the Strømligning comparison catalogue."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.utils import parsedate_to_datetime
import json
import logging
import unicodedata
from urllib.parse import urlsplit

import httpx

CATALOGUE_URL = "https://stromligning.dk/api/companies"
MAX_CATALOGUE_BYTES = 8 * 1024 * 1024
PRODUCT_TEXT_FIELDS = (
    "name", "remarks", "paymentConditions", "paymentFrequency", "bindingPeriod",
    "cancellationTerms", "cancellationPeriod", "discountConditions",
    "introductoryOfferConditions", "updated", "duration", "fixedPriceKind",
)

# HTTPX logs complete URLs, including household profile fields in the query.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class UpstreamError(Exception):
    def __init__(self, code: str, reset_at: str | None = None):
        super().__init__(code)
        self.code = code
        self.reset_at = reset_at


def safe_link(value):
    if not isinstance(value, str) or len(value) > 2048 or any(
        char.isspace() or char in '\\<>"' or unicodedata.category(char).startswith("C")
        for char in value
    ):
        return None
    try:
        url = urlsplit(value)
        if url.scheme in ("https", "http") and url.hostname and url.username is None:
            return value
    except ValueError:
        pass
    return None


def catalogue_text(value, limit=1024):
    if not isinstance(value, str):
        return None
    clean = "".join(
        " " if char.isspace() else char for char in value[:limit]
        if char.isspace() or not unicodedata.category(char).startswith("C")
    )
    return " ".join(clean.split()) or None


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
        supplier_name = catalogue_text(company.get("name"), 160)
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
            text_fields = {
                field: catalogue_text(product[field], 160 if field == "name" else 1024)
                for field in PRODUCT_TEXT_FIELDS if isinstance(product.get(field), str)
            }
            if not text_fields["name"]:
                raise UpstreamError("incomplete_data")
            fees = product.get("fees", [])
            if not isinstance(fees, list) or any(not isinstance(fee, dict) for fee in fees):
                raise UpstreamError("incomplete_data")
            offers.append({
                **product,
                **text_fields,
                "fees": [
                    {**fee, "name": catalogue_text(fee.get("name"), 160),
                     "conditions": catalogue_text(fee.get("conditions"))}
                    for fee in fees
                ],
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
    headers = {"Accept": "application/json", "Accept-Encoding": "identity", "Authorization": f"Bearer {key}"}
    # The catalogue accepts anonymous requests but explicitly rejects invalid Bearer keys.
    # Always send the credential, with no redirects or anonymous fallback.
    try:
        async with asyncio.timeout(12):
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(8, connect=3), follow_redirects=False, trust_env=False
            ) as client:
                async with client.stream("GET", CATALOGUE_URL, params=params, headers=headers) as response:
                    check_catalogue_response(response)
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(content) + len(chunk) > MAX_CATALOGUE_BYTES:
                            raise UpstreamError("incomplete_data")
                        content.extend(chunk)
    except (httpx.RequestError, TimeoutError):
        raise UpstreamError("upstream_unavailable") from None
    try:
        companies = json.loads(content, parse_float=Decimal, parse_constant=Decimal)
    except (ValueError, RecursionError):
        raise UpstreamError("incomplete_data") from None
    return normalize_catalogue(companies)


def check_catalogue_response(response):
    if response.status_code in (401, 403):
        raise UpstreamError("invalid_key")
    if response.status_code == 429:
        raise UpstreamError("rate_limited", rate_limit_reset(response.headers))
    if response.status_code != 200:
        raise UpstreamError("upstream_unavailable")
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise UpstreamError("incomplete_data")
