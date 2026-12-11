import os
import httpx
from adapters.timeouts import http_timeout_s
import xml.etree.ElementTree as ET
from typing import List, Dict

# Public Entrez API endpoint
BASE_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"


def _keyed(params: dict) -> dict:
    """Adds NCBI_API_KEY when set (raises the E-utilities limit from 3 to 10 requests/s)."""
    key = os.getenv("NCBI_API_KEY")
    return {**params, "api_key": key} if key else params

async def search_pubmed(query: str, max_results: int = 3) -> List[Dict[str, str]]:
    """Searches PubMed and returns articles with titles, PMIDs, and URLs.

    Returns [] when nothing matches. Raises on transport errors and non-2xx.
    """
    async with httpx.AsyncClient(trust_env=True, follow_redirects=True) as client:
        try:
            # Relaxed query: Include guidelines, reviews, recent articles, and books/chapters
            # Don't over-constrain - let relevance ranking work
            refined_query = f"{query} AND (Practice Guideline[pt] OR Review[pt] OR systematic[sb] OR guideline OR treatment OR therapy)"
            params = {
                "db": "pubmed",
                "term": refined_query,
                "retmode": "json",
                "retmax": max_results,
                "sort": "relevance"  # Use relevance instead of date
            }
            resp = await client.get(f"{BASE_URL}/esearch.fcgi", params=_keyed(params), timeout=http_timeout_s())
            resp.raise_for_status()
            data = resp.json()
            id_list = data.get("esearchresult", {}).get("idlist", [])
            
            if not id_list:
                return []

            fetch_params = {"db": "pubmed", "id": ",".join(id_list), "retmode": "xml"}
            summary_resp = await client.get(f"{BASE_URL}/efetch.fcgi", params=_keyed(fetch_params), timeout=http_timeout_s())
            summary_resp.raise_for_status()
            
            root = ET.fromstring(summary_resp.content)
            results = []
            
            for article in root.findall(".//PubmedArticle"):
                title_elem = article.find(".//ArticleTitle")
                pmid_elem = article.find(".//PMID")
                
                # Extract abstract text
                abstract_text = ""
                abstract_elems = article.findall(".//AbstractText")
                if abstract_elems:
                    abstract_parts = []
                    for abs_elem in abstract_elems:
                        # Handle structured abstracts with labels
                        label = abs_elem.get('Label', '')
                        text = abs_elem.text or ""
                        if label:
                            abstract_parts.append(f"{label}: {text}")
                        else:
                            abstract_parts.append(text)
                    abstract_text = " ".join(abstract_parts)
                
                if title_elem is not None and title_elem.text:
                    pmid = pmid_elem.text if pmid_elem is not None else ""
                    url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else ""
                    
                    results.append({
                        "title": title_elem.text,
                        "pmid": pmid,
                        "url": url,
                        "abstract": abstract_text
                    })
            
            return results[:max_results]
        except Exception:
            # Transport errors and non-2xx propagate so the caller's circuit breaker counts them.
            raise

async def search_pubmed_interactions(drug1: str, drug2: str) -> List[str]:
    """Interaction specific fallback."""
    query = f'{drug1} AND {drug2} AND "Drug Interactions"[MeSH Terms]'
    async with httpx.AsyncClient(trust_env=True) as client:
        try:
            params = {"db": "pubmed", "term": query, "retmode": "json", "retmax": 3}
            resp = await client.get(f"{BASE_URL}/esearch.fcgi", params=_keyed(params), timeout=http_timeout_s())
            resp.raise_for_status()
            ids = resp.json().get("esearchresult", {}).get("idlist", [])
            if not ids: return []

            fetch_resp = await client.get(f"{BASE_URL}/efetch.fcgi", params=_keyed({"db":"pubmed", "id":",".join(ids), "retmode":"xml"}), timeout=http_timeout_s())
            fetch_resp.raise_for_status()
            root = ET.fromstring(fetch_resp.content)
            results = []
            for art in root.findall(".//Article"):
                t = art.find(".//ArticleTitle")
                a = art.find(".//AbstractText")
                results.append(f"Title: {t.text if t is not None else 'N/A'}\nAbstract: {a.text if a is not None else 'No abstract'}")
            return results
        except Exception:
            raise
