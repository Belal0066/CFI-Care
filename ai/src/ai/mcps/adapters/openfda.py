import logging
import os
import httpx
from adapters.timeouts import http_timeout_s
from typing import Dict, Optional
from adapters.rxnav import normalize_drug_name

logger = logging.getLogger(__name__)

BASE_URL = "https://api.fda.gov/drug/label.json"

# Label sections the clinical questions need, with the character cap for each.
# drug_interactions and contraindications keep the keys the router and prompts
# already use ("interactions", "contraindications").
LABEL_SECTIONS = {
    "interactions": ("drug_interactions", 1500),
    "contraindications": ("contraindications", 1000),
    "warnings": ("warnings", 1000),
    "boxed_warning": ("boxed_warning", 1000),
    "warnings_and_cautions": ("warnings_and_cautions", 1000),
    "adverse_reactions": ("adverse_reactions", 1000),
}


def build_search(term: str) -> str:
    """openFDA search expression with real space separators.

    httpx encodes a literal "+" in params as %2B, which openFDA rejects. A space
    is encoded as "+", which is the documented form (search=a+AND+b).
    """
    t = term.replace('"', '')
    names = " OR ".join(f'{f}:"{t}"' for f in
                        ("openfda.generic_name", "openfda.brand_name", "generic_name", "brand_name"))
    exists = " OR ".join(f"_exists_:{field}" for field, _ in LABEL_SECTIONS.values())
    return f"({names}) AND ({exists})"


def _is_no_match(resp: httpx.Response) -> bool:
    """openFDA answers 404 with error.code NOT_FOUND when the query matched nothing."""
    try:
        return resp.json().get("error", {}).get("code") == "NOT_FOUND"
    except ValueError:
        return False


async def get_drug_interactions(drug_name: str) -> Optional[Dict]:
    """Label sections for one drug, or None when openFDA has no matching label.

    Raises on transport errors and non-2xx responses so the router's circuit
    breaker can count them.
    """
    try:
        search_term = await normalize_drug_name(drug_name) or drug_name
    except Exception as e:
        # Normalization is optional: fall back to the raw name instead of failing the lookup.
        logger.warning(f"RxNav normalization failed for '{drug_name}': {e}")
        search_term = drug_name
    search_term = search_term.replace('"', '')

    params = {"search": build_search(search_term), "limit": 2}
    if os.getenv("OPENFDA_API_KEY"):
        params["api_key"] = os.getenv("OPENFDA_API_KEY")

    async with httpx.AsyncClient(trust_env=True, follow_redirects=True) as client:
        resp = await client.get(BASE_URL, params=params, timeout=http_timeout_s())

    if resp.status_code == 404 and _is_no_match(resp):
        return None
    resp.raise_for_status()
    results = resp.json().get("results", [])
    if not results:
        return None

    top = results[0]
    out = {"drug_name": search_term}
    for key, (field, cap) in LABEL_SECTIONS.items():
        value = top.get(field)
        if value:
            out[key] = (value[0] if isinstance(value, list) else str(value))[:cap]
        elif key == "interactions":
            out[key] = "No specific interaction data in label"
        elif key == "contraindications":
            out[key] = "N/A"
    return out
