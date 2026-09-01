#!/usr/bin/env python3
"""
Functional assertions for the dry run (audit EV P0-6). The old pass rule was
"0 crashes, 0 parse failures, 0 egress violations"; a run could pass while the
system answered nothing, never called a tool, and the scorer was untested.

    python eval/dryrun_check.py --runs-dir R --scores-dir S [--require-forced-tool full_mcp]

Fails (exit 1) unless, over the dry-run rows:
  * no row crashed and every row has a non-empty answer (abstained rows carry the abstention message);
  * the graph config abstained at least once when Block D was run;
  * a forced-tool config (mode: mcp) called MedMCP on at least min(3, n) Block C rows
    and the MCP evidence had non-error content on at least one;
  * every row has at least one LLM call and non-null prompt/completion token counts;
  * the scorer ran on this output: one score row per run row, with no judge failures,
    and a score field present for every scored block.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.common import read_jsonl  # noqa: E402


def check_dry_run(runs: dict[str, list[dict]], scores: dict[str, list[dict]] | None,
                  forced_tool_configs: tuple[str, ...] = ()) -> list[str]:
    """runs/scores: config file stem -> rows. Returns a list of failures (empty = pass)."""
    fails: list[str] = []
    if not runs:
        return ["no dry-run files found"]
    for name, rows in runs.items():
        if not rows:
            fails.append(f"{name}: no rows")
            continue
        crashed = [r["id"] for r in rows if r.get("error")]
        if crashed:
            fails.append(f"{name}: crashed rows {crashed}")
        empty = [r["id"] for r in rows if not r.get("error") and not (r.get("answer") or "").strip()]
        if empty:
            fails.append(f"{name}: empty answers on {empty} (abstained rows must carry the abstention message)")
        no_tokens = [r["id"] for r in rows if not r.get("error") and not any(
            c.get("prompt_tokens") is not None and c.get("completion_tokens") is not None for c in r.get("llm_calls") or [])]
        if no_tokens:
            fails.append(f"{name}: no LLM call with token counts on {no_tokens}")
        graph = [r for r in rows if "naive_retrieve" not in (r.get("path") or [])]
        d_rows = [r for r in graph if r["block"] == "D"]
        if d_rows and not any(r.get("abstained") for r in d_rows) and name.split("__")[-1] not in forced_tool_configs:
            fails.append(f"{name}: no Block D row abstained (the abstention path is untested)")
        if name.split("__")[-1] in forced_tool_configs:
            c_rows = [r for r in rows if r["block"] == "C"]
            need = min(3, len(c_rows))
            called = [r for r in c_rows if r.get("mcp_called")]
            if len(called) < need:
                fails.append(f"{name}: forced-tool config called MedMCP on {len(called)} of {len(c_rows)} Block C rows (need {need})")
            if c_rows and not any((e.get("content") or "").strip() and not (e.get("content") or "").lower().startswith("openfda error")
                                  for r in called for e in r.get("evidence_items") or []):
                fails.append(f"{name}: no MCP evidence with non-error content")
    if scores is None:
        fails.append("scorer was not run on the dry-run output (judge and Ragas are first exercised after the GPU is gone)")
    else:
        for name, rows in runs.items():
            sc = scores.get(name)
            if sc is None or len(sc) != len(rows):
                fails.append(f"{name}: scorer produced {0 if sc is None else len(sc)} rows for {len(rows)} run rows")
                continue
            if any(s.get("judge_failed") for s in sc):
                fails.append(f"{name}: judge failures {[s['id'] for s in sc if s.get('judge_failed')]}")
            for s in sc:
                if s["block"] in ("A", "B") and s.get("correct_bench") is None:
                    fails.append(f"{name}: {s['id']} has no correct_bench")
                if s["block"] == "C" and s.get("coverage") is None:
                    fails.append(f"{name}: {s['id']} has no coverage")
    return fails


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs-dir", type=Path, required=True)
    ap.add_argument("--scores-dir", type=Path, default=None)
    ap.add_argument("--experiment", default="dryrun")
    ap.add_argument("--require-forced-tool", default="full_mcp")
    args = ap.parse_args()
    runs = {p.stem: list({r["id"]: r for r in read_jsonl(p)}.values())
            for p in sorted(args.runs_dir.glob(f"{args.experiment}__*.jsonl"))}
    scores = None
    if args.scores_dir and args.scores_dir.exists():
        scores = {p.stem: read_jsonl(p) for p in sorted(args.scores_dir.glob(f"{args.experiment}__*.jsonl"))}
        scores = scores or None
    fails = check_dry_run(runs, scores, tuple(x for x in args.require_forced_tool.split(",") if x))
    for f in fails:
        print(f"  FAIL {f}")
    print("DRY RUN FUNCTIONAL CHECK " + ("FAILED" if fails else "PASSED"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
