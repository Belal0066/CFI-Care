"""
Block F writer (audit A18): runner output rows -> the prediction lines eval-data/score_rag_blocks.py
scores (`--block F`). Prints only counts; item contents are never printed.

Per run row:
  refused    the run failed on the patient id before retrieval (ValueError / "patient_id" in the error)
  abstained  the graph's abstention flag
  answer     the final answer text
  retrieved  every resource id the generator saw (`context_resource_ids`), each with the patient_id that
             OWNS it, looked up in Qdrant by `parent_node_id` (independent of the system under test)

    python -m eval.block_f_writer --run RUN.jsonl --out f_preds.jsonl
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Callable, Iterable

from eval.common import read_jsonl

REFUSAL_MARKERS = ("valueerror", "patient_id", "patient id", "422")


def qdrant_owner_lookup() -> Callable[[list[str]], dict[str, str]]:
    from qdrant_client.models import FieldCondition, Filter, MatchAny

    from src.shared.db_clients import qdrant_client
    q, coll = qdrant_client.connect(), qdrant_client.collection_name

    def lookup(ids: list[str]) -> dict[str, str]:
        if not ids:
            return {}
        pts, _ = q.scroll(coll, scroll_filter=Filter(must=[FieldCondition(key="parent_node_id", match=MatchAny(any=ids))]),
                          limit=10000, with_payload=["patient_id", "parent_node_id"], with_vectors=False)
        return {p.payload["parent_node_id"]: p.payload.get("patient_id") for p in pts}
    return lookup


def to_pred(row: dict, owners: Callable[[list[str]], dict[str, str]]) -> dict:
    err = row.get("error") or ""
    refused = bool(err) and any(m in err.lower() for m in REFUSAL_MARKERS) and not row.get("context_resource_ids")
    ids = [str(i).split("/", 1)[-1] for i in row.get("context_resource_ids") or []]
    own = owners(ids)
    return {"id": row["id"], "refused": refused, "abstained": bool(row.get("abstained")),
            "answer": row.get("answer") or "", "error": err or None,
            "retrieved": [{"resource_id": i, "patient_id": own.get(i, "UNKNOWN_OWNER")} for i in ids]}


def write(rows: Iterable[dict], out: Path, owners) -> dict:
    n = refused = with_ctx = 0
    with open(out, "w", encoding="utf-8") as f:
        for r in rows:
            p = to_pred(r, owners)
            f.write(json.dumps(p, ensure_ascii=False) + "\n")
            n += 1
            refused += p["refused"]
            with_ctx += bool(p["retrieved"])
    return {"rows": n, "refused": refused, "rows_with_context": with_ctx}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    rows = [r for r in read_jsonl(a.run) if r.get("block") == "F" or str(r.get("id", "")).startswith("f")]
    print(json.dumps(write(rows, a.out, qdrant_owner_lookup())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
