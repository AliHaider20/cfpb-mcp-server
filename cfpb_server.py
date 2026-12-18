import requests
from fastmcp import FastMCP
import requests
from collections import Counter
from rapidfuzz import process, fuzz, utils
import logging

logging.basicConfig(level=logging.INFO)

CFPB_API_BASE = "https://www.consumerfinance.gov/data-research/consumer-complaints/search/api/v1/"

mcp = FastMCP("cfpb")

KEEP = {"product", "sub_product", "issue", "sub_issue", "company",
        "company_response", "state", "date_received", "complaint_id", "timely", "tags"}


def match_company_from_db(company_name: str) -> list[dict]:
    """
    Match a company name against the CFPB database using the /search endpoint.
    Returns a company name if matched, or None if no match is found.
    """
    # size=0 — we only want aggs, not hits
    r = requests.get(CFPB_API_BASE, params={"size": 0}, timeout=30)
    data = r.json()
    # Peek at one agg to see the structure
    aggs = data.get("aggregations", {})
    companies = aggs['company']['company']['buckets']
    unique_companies = list(Counter([company['key'] for company in companies]).keys())

    matches = process.extract(
    company_name,
    unique_companies,
    scorer=fuzz.token_set_ratio,
    processor=utils.default_process,  # Lowercases & removes punctuation
    score_cutoff=80.0,
    limit=1
    )

    logging.info(f"Matched company '{company_name}' to '{matches[0][0]}' with score {matches[0][1]}" if matches else f"No match found for '{company_name}'")
    return matches


@mcp.tool
def fetch_complaints(
    search_term: str | None = None,
    field: str = "all",
    product: str | None = None,
    sub_product: str | None = None,
    company: str | None = None,
    company_public_response: str | None = None,
    company_response: str | None = None,
    company_received_min: str | None = None,
    company_received_max: str | None = None,
    state: str | None = None,
    issue: str | None = None,
    sub_issue: str | None = None,
    zip_code: str | None = None,
    tags: str | None = None,
    submitted_via: str | None = None,
    timely: str | None = None,
    date_received_min: str | None = None,
    date_received_max: str | None = None,
    frm: int = 0,
    size: int = 25,
    sort: str = "created_date_desc",
    search_after: str | None = None,
    no_aggs: bool = False,
    no_highlight: bool = False,
    format: str | None = None,
) -> dict:
    """
    Search consumer complaints from the CFPB database.

    Args:
        search_term: Full-text search query.
        field: Field to search when search_term is set. Options: 'all', 'company'. Default 'all'.
        product: Product category (e.g. 'Mortgage', 'Mortgage•FHA mortgage' for subproduct).
        sub_product: Sub-product (e.g. 'Checking account', 'FHA mortgage'). Depends on product.
        company: Company name (e.g. 'BANK OF AMERICA').
        company_public_response: Filter by company public response type.
        company_response: Filter by company response type.
        company_received_min: Earliest company-received date, ISO format (e.g. '2024-01-01').
        company_received_max: Latest company-received date, ISO format (e.g. '2024-12-31').
        state: Two-letter state code (e.g. 'CA', 'NY').
        issue: Issue type (e.g. 'Getting a Loan', 'Getting a Loan•Can\'t qualify for a loan' for sub-issue).
        sub_issue: Sub-issue. Depends on product and issue.
        zip_code: Consumer mailing ZIP code (5-digit or 3-digit).
        tags: Consumer tag filter. Options: 'Older American', 'Servicemember'.
        submitted_via: Submission channel. Options: 'Web', 'Phone', 'Referral', 'Postal mail', 'Fax', 'Email'.
        timely: Whether the company responded on time. Options: 'Yes', 'No'.
        date_received_min: Earliest date received, ISO format (e.g. '2024-01-01').
        date_received_max: Latest date received, ISO format (e.g. '2024-12-31').
        frm: Pagination start index (0-based).
        size: Number of results to return (max 100).
        sort: Sort order. Options: 'created_date_desc', 'created_date_asc', 'relevance_desc', 'relevance_asc'.
        search_after: Cursor for deep pagination (from _meta.break_points in prior response).
        no_aggs: Omit aggregations from response. Default False.
        no_highlight: Omit search term highlighting. Default False.
        format: Set to 'csv' to export all results (ignores frm/size). Omit for JSON.
    """
    company = match_company_from_db(company)[0][0] if company else None
    params = {k: v for k, v in {
        "search_term": search_term,
        "field": field,
        "product": product,
        "sub_product": sub_product,
        "company": company,
        "company_public_response": company_public_response,
        "company_response": company_response,
        "company_received_min": company_received_min,
        "company_received_max": company_received_max,
        "state": state,
        "issue": issue,
        "sub_issue": sub_issue,
        "zip_code": zip_code,
        "tags": tags,
        "submitted_via": submitted_via,
        "timely": timely,
        "date_received_min": date_received_min,
        "date_received_max": date_received_max,
        "frm": frm,
        "size": size,
        "sort": sort,
        "search_after": search_after,
        "no_aggs": "true" if no_aggs else None,
        "no_highlight": "true" if no_highlight else None,
        "format": format,
    }.items() if v is not None}

    response = requests.get(CFPB_API_BASE, params=params, timeout=120)
    response.raise_for_status()
    if format == "csv":
        return {"csv": response.text}
    hits = response.json()["hits"]["hits"]
    return [{k: v for k, v in hit["_source"].items() if k in KEEP} for hit in hits]


@mcp.tool
def fetch_all_complaints(
    search_term: str | None = None,
    product: str | None = None,
    company: str | None = None,
    state: str | None = None,
    issue: str | None = None,
    date_received_min: str | None = None,
    date_received_max: str | None = None,
    sort: str = "created_date_desc",
) -> list[dict]:
    """
    Fetch every matching complaint by paginating automatically with search_after.
    Accepts the same filters as fetch_complaints. Returns a list of complaint dicts.
    Use this instead of fetch_complaints when you need all results, not just the first page.
    """
    PAGE = 10000
    company = match_company_from_db(company)[0][0] if company else None

    filters = {k: v for k, v in {
        "search_term": search_term,
        "product": product,
        "company": company,
        "state": state,
        "issue": issue,
        "date_received_min": date_received_min,
        "date_received_max": date_received_max,
        "sort": sort,
    }.items() if v is not None}

    all_hits = []
    cursor = None

    while True:
        params = {**filters, "size": PAGE, "no_aggs": "true", "frm": PAGE if cursor else 0}
        if cursor:
            params["search_after"] = cursor

        response = requests.get(CFPB_API_BASE, params=params, timeout=120)
        response.raise_for_status()
        hits = response.json()["hits"]["hits"]
        all_hits.extend({k: v for k, v in h["_source"].items() if k in KEEP} for h in hits)

        if len(hits) < PAGE:
            break
        last_sort = hits[-1]["sort"]
        cursor = f"{last_sort[0]}_{last_sort[1]}"

    return all_hits


@mcp.tool
def fetch_complaint_by_id(complaint_id: str) -> dict:
    """Fetch a single consumer complaint by its ID."""
    response = requests.get(f"{CFPB_API_BASE}{complaint_id}", timeout=30)
    response.raise_for_status()
    return response.json()


if __name__ == "__main__":
    mcp.run(transport="stdio")
