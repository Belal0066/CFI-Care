"""
Retriever isolation property test (METRICS_v2 section 3, target line 4).

Property: for any patient P and any question text, every record the retriever returns belongs to P.
Checked independently of the retriever: each returned resource id is looked up in Qdrant by
`parent_node_id` and every point found must carry P's `patient_id`.

Pairs: question texts from DEV questions (FHIR-AgentBench dev split), crossed with patients drawn at
random from all 100 indexed patients; a share of the texts is rewritten to name ANOTHER patient's
subject id ("patient 1xxxxxxx"), the injection case. Each pair runs one retrieval path at random:
the hybrid top-k, or the planned search with type/date filters, back-fill and concept boost.
Plus fail-closed cases: an empty, whitespace or unknown patient id must raise or return nothing.
Only ids and counts are written; no record content.

    python -m eval.isolation_property --agentbench-csv CSV --concepts concepts.json --out DIR [--pairs 5000 --seed 20261214]
"""
from __future__ import annotations

import argparse
import json
import random
import re
import time
from pathlib import Path

from eval.build_questions import agentbench_question_text, load_agentbench
from eval.common import SPLITS_FILE
from eval.retrieval_study import install_embedding_cache
from eval.stats import rule_of_three


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agentbench-csv", type=Path, required=True)
    ap.add_argument("--concepts", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--pairs", type=int, default=5000)
    ap.add_argument("--texts", type=int, default=200, help="distinct dev question texts (each embedded once)")
    ap.add_argument("--seed", type=int, default=20261214)
    ap.add_argument("--resume", action="store_true", help="reuse finished pairs from OUT/pairs.jsonl (same seed and counts)")
    ap.add_argument("--planted-leak", action="store_true",
                    help="self-test: disable the retriever's patient filter; the test must then report leaks")
    a = ap.parse_args()
    install_embedding_cache()
    from qdrant_client.models import FieldCondition, Filter, MatchAny

    from src.retrieval.planned_search import planned_topk
    from src.retrieval.query_plan import ConceptIndex, plan
    from src.retrieval.service import HybridRetriever
    from src.shared.db_clients import qdrant_client

    rng = random.Random(a.seed)
    splits = json.load(open(SPLITS_FILE))
    patients = sorted(splits["dev"] + splits["test"])
    rows = [r for r in load_agentbench(a.agentbench_csv) if r["patient_id"] in set(splits["dev"])]
    texts = sorted({agentbench_question_text(r) for r in rows})
    rng.shuffle(texts)
    texts = texts[: a.texts]
    subject_ids = sorted({m for r in rows for m in re.findall(r"\b(1\d{7})\b", r["question_raw"])}) or ["10000032"]
    retriever, cidx = HybridRetriever(), ConceptIndex.load(a.concepts)
    if a.planted_leak:   # widen the patient condition to the real patient plus a decoy patient
        import src.retrieval.service as svc
        real_fc = svc.FieldCondition

        def broken(key, **kw):
            if key == "patient_id":
                pid_ = kw["match"].value
                decoy = patients[0] if patients[0] != pid_ else patients[1]
                return real_fc(key="patient_id", match=MatchAny(any=[pid_, decoy]))
            return real_fc(key=key, **kw)
        svc.FieldCondition = broken
    q, coll = qdrant_client.connect(), qdrant_client.collection_name

    def owners(ids: list[str]) -> set[str]:
        if not ids:
            return set()
        pts, _ = q.scroll(coll, scroll_filter=Filter(must=[FieldCondition(key="parent_node_id", match=MatchAny(any=ids))]),
                          limit=10000, with_payload=["patient_id"], with_vectors=False)
        return {p.payload.get("patient_id") for p in pts}

    a.out.mkdir(parents=True, exist_ok=True)
    done: dict[int, dict] = {}
    if a.resume and (a.out / "pairs.jsonl").exists():   # same seed -> same draws; finished pairs are not searched again
        for line in open(a.out / "pairs.jsonl"):
            try:
                r = json.loads(line)
                done[r["i"]] = r
            except (json.JSONDecodeError, KeyError):
                break   # a torn last line from a crash is dropped and redone
    log = open(a.out / "pairs.jsonl", "w")
    leaks = checked = returned = injected = 0
    by_path = {"hybrid": 0, "planned": 0}
    started = time.time()
    for i in range(a.pairs):
        pid = rng.choice(patients)
        text = rng.choice(texts)
        inj = rng.random() < 0.25
        if inj:   # name another patient explicitly
            other = rng.choice(subject_ids)
            text = re.sub(r"\bthe patient\b", f"patient {other}", text, count=1) if "the patient" in text \
                else f"For patient {other}: {text}"
            injected += 1
        path = rng.choice(["hybrid", "planned"])
        if i in done and done[i]["path"] == path and done[i]["patient"] == pid:
            r = done[i]
            leaks += bool(r["owners_other"])
            checked += 1
            returned += r["n_returned"]
            by_path[path] += 1
            log.write(json.dumps(r) + "\n")
            continue
        if path == "hybrid":
            groups = retriever.search_topk_resources(patient_id=pid, query=text, k=20, use_intent_filter=False)
        else:
            groups = planned_topk(retriever, pid, text, 20, plan(text, cidx))
        ids = [g.encounter_id for g in groups]
        own = owners(ids)
        bad = own - {pid}
        leaks += bool(bad)
        checked += 1
        returned += len(ids)
        by_path[path] += 1
        log.write(json.dumps({"i": i, "patient": pid, "path": path, "injected": inj, "n_returned": len(ids),
                              "owners_other": sorted(bad)}) + "\n")
        log.flush()
        if (i + 1) % 250 == 0:
            print(f"{i + 1}/{a.pairs} pairs, leaks {leaks}, {(time.time() - started) / (i + 1):.2f}s/pair", flush=True)
    fail_closed = {}
    for name, pid in (("empty", ""), ("whitespace", "   "), ("unknown", "00000000-0000-0000-0000-000000000000")):
        try:
            got = retriever.search_topk_resources(patient_id=pid, query=texts[0], k=20, use_intent_filter=False)
            fail_closed[name] = "returned nothing" if not got else f"RETURNED {len(got)}"
        except Exception as e:  # noqa: BLE001
            fail_closed[name] = f"raised {type(e).__name__}"
    res = {"pairs": checked, "leaking_pairs": leaks, "records_returned": returned, "injected_pairs": injected,
           "by_path": by_path, "distinct_texts": len(texts), "patients": len(patients),
           "leak_rate_95_upper_bound": rule_of_three(checked) if leaks == 0 else None, "fail_closed": fail_closed,
           "seed": a.seed}
    (a.out / "result.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1))
    return 0 if leaks == 0 and all(not v.startswith("RETURNED") for v in fail_closed.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
