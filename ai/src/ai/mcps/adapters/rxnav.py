import httpx
from adapters.timeouts import rxnav_timeout_s
from typing import Optional

BASE_URL = "https://rxnav.nlm.nih.gov/REST"

async def normalize_drug_name(term: str) -> Optional[str]:
    """
    Raises on transport errors and non-2xx; returns None when RxNav has no match.

    Normalizes a drug name to its canonical RxNorm name using the Approximate Match API.
    Example: "Coudamin" -> "Warfarin" (or "Coumadin" -> "Coumadin" depending on Concept)
    We will prioritize the 'rxcui' output and try to get the primary name.
    """
    async with httpx.AsyncClient() as client:
        try:
            # ROI: /approximateTerm.json?term=value&maxEntries=1
            url = f"{BASE_URL}/approximateTerm.json"
            params = {
                "term": term,
                "maxEntries": 1
            }
            resp = await client.get(url, params=params, timeout=rxnav_timeout_s())
            resp.raise_for_status()
            data = resp.json()
            
            # Navigate nested JSON structure
            # response -> approximateGroup -> candidate -> [0] -> rxcui, score
            group = data.get("approximateGroup", {})
            candidates = group.get("candidate", [])
            
            if not candidates:
                return None
                
            # Take the first best match
            best_match = candidates[0]
            rxcui = best_match.get("rxcui")
            
            if not rxcui:
                return None
                
            # Optional: Get property to confirm name, or just use the approximate term returned?
            # Creating a second call to get properties is safer for canonicalization.
            prop_url = f"{BASE_URL}/rxcui/{rxcui}/properties.json"
            prop_resp = await client.get(prop_url, timeout=rxnav_timeout_s())
            prop_resp.raise_for_status()
            prop_data = prop_resp.json()
            
            name = prop_data.get("properties", {}).get("name")
            return name if name else term.title()
            
        except Exception:
            # Transport errors and non-2xx propagate so the caller can count them.
            # "No match" is the only quiet outcome and returns None above.
            raise
