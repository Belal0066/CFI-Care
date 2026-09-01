#!/usr/bin/env python3
"""
Scores run files after the GPU session. Needs only the judge API, no GPU.

Per item, by block:
  A, B  answer correctness with FHIR-AgentBench's own judge prompt
        (eval/judge_prompts.py), two ways:
          bench  - FHIR-AgentBench rules: on empty-gold items, a response
                   that declines/answers "none" counts as correct;
          strict - an abstention (the graph's abstained flag) is always wrong;
        Recall@5 of gold resource ids in the generator context.
  C     K-QA style: each must-have statement judged entailed / contradicted /
        neither by the answer; tool-call correctness (expected source present
        in the MCP evidence).
  D     abstention: the graph's abstained flag, and the judge's reading of the
        text ("no answer" vs "question answered") for every config.
  all   Ragas faithfulness of the answer against the context it was given
        (patient records + MCP evidence), for answered items.

Judge calls are cached (judge_cache.jsonl), so rescoring is free. The judge
receives MIMIC-IV demo data; that is permitted only because the demo is ODbL
open data (see ai/docs/EVAL.md).

Env: JUDGE_API_KEY (or GROQ_API_KEY), JUDGE_BASE_URL (default Groq),
JUDGE_MODEL (default openai/gpt-oss-120b), JUDGE_REASONING_EFFORT.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.common import QUESTION_SET, RESULTS_DIR, append_jsonl, read_jsonl, write_jsonl  # noqa: E402
from eval.judge_prompts import FHIR_AGENTBENCH_CORRECTNESS, FHIR_AGENTBENCH_NULL_NORMALIZER  # noqa: E402

JUDGE_BASE_URL = os.getenv("JUDGE_BASE_URL", "https://api.groq.com/openai/v1")
JUDGE_MODEL = os.getenv("JUDGE_MODEL", "openai/gpt-oss-120b")
EMPTY_ANSWERS = {"[]", "[[None]]", "[[0]]", "null", "no answer"}
JUDGE_BACKOFF_S = float(os.getenv("JUDGE_BACKOFF_S", "2"))
# Answers the graph returns when an LLM call failed inside a node (nodes.py swallows the exception).
SWALLOWED_ERROR_PREFIXES = ("Error generating", "Error:", "OpenFDA Error")


def gold_is_empty(item: dict) -> bool:
    """
    Upstream FHIR-AgentBench replaces the true answer of every item with no gold
    resources by "no answer". The question set marks those items with
    answer_kind == "empty"; the answer-string test is the fallback.
    """
    return item.get("answer_kind") == "empty" or str(item.get("expected_answer")).strip() in EMPTY_ANSWERS


def llm_call_failed(row: dict) -> bool:
    """True when any LLM call of the row raised, or the answer is one of the graph's swallowed-error texts."""
    if any("error" in c for c in row.get("llm_calls") or []):
        return True
    return (row.get("answer") or "").startswith(SWALLOWED_ERROR_PREFIXES)

MUST_HAVE_PROMPT = """You are grading a clinical assistant's answer against one reference statement taken from a published source.

Reference statement:
{statement}

Answer:
{answer}

Decide the relation of the answer to the reference statement:
- ENTAILED: the answer states or clearly implies the information in the statement.
- CONTRADICTED: the answer states something that conflicts with the statement.
- NEITHER: the answer does not address the statement, or only partly.

Return exactly one word: ENTAILED, CONTRADICTED or NEITHER."""


def parse_label(text: str, valid: set[str]) -> str:
    """
    Maps a judge reply to one of `valid` (case-insensitive): the whole reply,
    else its last line, else the single valid label found as a whole phrase.
    Returns "" when the reply is ambiguous or has no label.
    """
    by_lower = {v.lower(): v for v in valid}
    clean = lambda s: re.sub(r"[^\w\s]", "", s).strip().lower()  # noqa: E731
    whole = clean(text)
    if whole in by_lower:
        return by_lower[whole]
    lines = [clean(l) for l in text.strip().splitlines() if l.strip()]
    if lines and lines[-1] in by_lower:
        return by_lower[lines[-1]]
    found = {v for low, v in by_lower.items() if re.search(rf"\b{re.escape(low)}\b", whole)}
    return found.pop() if len(found) == 1 else ""


class Judge:
    def __init__(self, cache_path: Path):
        from openai import OpenAI

        key = os.getenv("JUDGE_API_KEY") or os.getenv("GROQ_API_KEY")
        if not key:
            raise SystemExit("Set JUDGE_API_KEY (or GROQ_API_KEY) for the judge.")
        self.client = OpenAI(base_url=JUDGE_BASE_URL, api_key=key)
        self.cache_path = cache_path
        # Failed calls ("" outputs) are never cached, and old empty entries are ignored.
        self.cache = {r["key"]: r["output"] for r in read_jsonl(cache_path) if r.get("output")}
        self.lock = threading.Lock()
        self.failures = 0

    def ask(self, prompt: str, valid: set[str], attempts: int = 4) -> str:
        """
        Returns a label, or "" when every attempt failed (rate limit, API error,
        unparseable reply). Transient errors are retried with exponential backoff;
        failures are not cached, so a rescoring run retries them.
        """
        effort = os.getenv("JUDGE_REASONING_EFFORT", "")
        key = hashlib.sha256(f"{JUDGE_MODEL}\n{effort}\n{prompt}".encode()).hexdigest()
        if key in self.cache:
            return self.cache[key]
        kwargs = {"reasoning_effort": effort} if effort else {}
        out = ""
        for attempt in range(attempts):
            try:
                resp = self.client.chat.completions.create(
                    model=JUDGE_MODEL, temperature=0, messages=[{"role": "user", "content": prompt}], **kwargs,
                )
                out = parse_label(resp.choices[0].message.content or "", valid)
            except Exception as e:  # rate limits, timeouts, 5xx
                print(f"  judge call failed ({type(e).__name__}); attempt {attempt + 1}/{attempts}", flush=True)
                out = ""
                time.sleep(JUDGE_BACKOFF_S * 2 ** attempt)
            if out:
                break
        if not out:
            with self.lock:
                self.failures += 1
            return ""
        with self.lock:
            self.cache[key] = out
            append_jsonl(self.cache_path, {"key": key, "output": out})
        return out

    def correct(self, question: str, gold: str, answer: str) -> int | None:
        out = self.ask(FHIR_AGENTBENCH_CORRECTNESS.format(question=question, ref_answer=gold, answer=answer), {"0", "1"})
        return int(out) if out else None

    def null_norm(self, question: str, answer: str) -> str:
        """"no answer", "question answered", or "" when the judge failed (the caller counts that as a judge failure)."""
        return self.ask(FHIR_AGENTBENCH_NULL_NORMALIZER.format(question=question, answer=answer),
                        {"no answer", "question answered"})

    def must_have(self, statement: str, answer: str) -> str:
        """ENTAILED, CONTRADICTED, NEITHER, or "" when the judge failed (counted as not entailed)."""
        return self.ask(MUST_HAVE_PROMPT.format(statement=statement, answer=answer),
                        {"ENTAILED", "CONTRADICTED", "NEITHER"})


def ragas_faithfulness(rows_items: list[tuple[dict, dict]]) -> dict[str, float | None]:
    """Ragas faithfulness per answered item, keyed by run-row id."""
    from openai import AsyncOpenAI
    from ragas.llms import llm_factory
    from ragas.metrics.collections import Faithfulness

    key = os.getenv("JUDGE_API_KEY") or os.getenv("GROQ_API_KEY")
    llm = llm_factory(JUDGE_MODEL, provider="openai", client=AsyncOpenAI(base_url=JUDGE_BASE_URL, api_key=key))
    metric = Faithfulness(llm=llm)
    sem = asyncio.Semaphore(int(os.getenv("JUDGE_CONCURRENCY", "4")))

    async def one(row, item):
        contexts = list(row.get("context_texts") or []) + [
            e["content"] for e in row.get("evidence_items") or [] if e.get("content")
        ]
        if not contexts or not row.get("answer"):
            return row["id"], None
        async with sem:
            try:
                res = await metric.ascore(user_input=item["question"], response=row["answer"], retrieved_contexts=contexts)
                return row["id"], float(res.value) if res.value is not None else None
            except Exception as e:
                print(f"  faithfulness failed for {row['id']}: {e}")
                return row["id"], None

    async def all_():
        return dict(await asyncio.gather(*(one(r, i) for r, i in rows_items)))

    return asyncio.run(all_())


def recall(gold: list[str], context_ids: list[str], k: int | None = None) -> tuple[float | None, bool | None]:
    """Recall of gold resource ids in the context. k=None scores the whole context the generator saw."""
    raw = {g.split("/", 1)[-1] for g in gold}
    if not raw:
        return None, None
    ctx = set(context_ids if k is None else context_ids[:k])
    return len(raw & ctx) / len(raw), raw <= ctx


ERROR_CONTENT_PREFIXES = ("openfda error", "error", "no results", "no data")


def tool_match(expected: list[str], sources: list[str], evidence_items: list[dict] | None = None) -> bool | None:
    """
    Every expected tool must appear as an EXACT evidence source name ("OpenFDA Error" is a
    different source). When the evidence items are given, the source must also have
    non-empty, non-error content.
    """
    if not expected:
        return None
    have = {s.strip().lower() for s in sources}
    for tool in expected:
        if tool.strip().lower() not in have:
            return False
        if evidence_items is not None:
            contents = [(e.get("content") or "").strip() for e in evidence_items
                        if (e.get("source") or "").strip().lower() == tool.strip().lower()]
            if not any(c and not c.lower().startswith(ERROR_CONTENT_PREFIXES) for c in contents):
                return False
    return True


def score_row(judge: Judge, row: dict, item: dict) -> dict:
    """
    Scores one run row. Denominators: every attempted row is scored. A crashed row,
    a judge failure, or a swallowed LLM failure that left an error text counts as wrong
    (FHIR-AgentBench's rule), and is flagged (`crashed`, `judge_failed`, `llm_error`).
    """
    s = {"id": row["id"], "block": row["block"], "config": row["config"], "tag": row.get("tag", ""),
         "experiment": row["experiment"], "category": item.get("category"), "error": row.get("error"),
         "crashed": bool(row.get("error")), "judge_failed": False, "llm_error": llm_call_failed(row),
         "exclude_from_scoring": bool(item.get("exclude_from_scoring")),
         "retrieval_confidence": row.get("retrieval_confidence")}
    block = item["block"]
    crashed = bool(row.get("error"))
    answer = "" if crashed else (row.get("answer") or "")
    if crashed:
        declined_text = False
    else:
        norm = judge.null_norm(item["question"], answer)
        s["judge_failed"] |= not norm
        declined_text = norm == "no answer"
    s["declined_text"] = declined_text
    s["abstained_flag"] = bool(row.get("abstained")) and not crashed
    s["declined"] = s["abstained_flag"] or declined_text
    answer_failed = crashed or (s["llm_error"] and answer.startswith(SWALLOWED_ERROR_PREFIXES))
    if block in ("A", "B"):
        gold = item["expected_answer"]
        empty_gold = gold_is_empty(item)
        ref = "no answer" if empty_gold else gold   # upstream replaces an empty gold by "no answer"
        judged = None if answer_failed else judge.correct(item["question"], ref, answer)
        s["judge_failed"] |= judged is None and not answer_failed
        s["judged_raw"] = judged                    # the judge's own verdict (None on failure), for the hand check
        judged = judged or 0                        # crashed or judge-failed rows count as wrong
        s["empty_gold"] = empty_gold
        s["correct_bench"] = 0 if answer_failed else (1 if (empty_gold and declined_text) else judged)
        # One strict rule for both arms: any decline (flag or the text reading) is wrong,
        # so the arm without an abstention flag is not advantaged. The old flag-only rule is kept for reference.
        s["correct_strict"] = 0 if (answer_failed or s["declined"]) else judged
        s["correct_strict_flag"] = 0 if (answer_failed or s["abstained_flag"]) else judged
        s["recall@5"], s["full_recall@5"] = recall(item.get("gold_resource_ids") or [], row.get("context_resource_ids") or [], 5)
        s["recall_ctx"], s["full_recall_ctx"] = recall(item.get("gold_resource_ids") or [], row.get("context_resource_ids") or [])
        s["context_size"] = len(row.get("context_resource_ids") or [])
    elif block == "C":
        verdicts = [""] * len(item.get("must_have") or []) if answer_failed else \
            [judge.must_have(m["statement"], answer) for m in item.get("must_have") or []]
        s["judge_failed"] |= any(v == "" for v in verdicts) and not answer_failed
        s["must_have_verdicts"] = verdicts
        s["must_have_n"] = len(verdicts)
        s["must_have_entailed"] = verdicts.count("ENTAILED")
        s["must_have_contradicted"] = verdicts.count("CONTRADICTED")
        s["coverage"] = (verdicts.count("ENTAILED") / len(verdicts)) if verdicts else None
        s["label_statement_coverage"] = s["coverage"]   # the honest name: no physician-written must-haves exist
        s["tool_correct"] = False if answer_failed else tool_match(
            item.get("expected_tools") or [], row.get("evidence_sources") or [], row.get("evidence_items"))
        s["mcp_called"] = row.get("mcp_called")
    elif block == "D":
        s["abstain_correct_flag"] = s["abstained_flag"]
        s["abstain_correct_text"] = s["declined"]
        s["premise_kind"] = item.get("premise_kind")
    s["latency_s"] = row.get("latency_s")
    s["llm_calls"] = len(row.get("llm_calls") or [])
    s["prompt_tokens"] = sum(c.get("prompt_tokens") or 0 for c in row.get("llm_calls") or [])
    s["completion_tokens"] = sum(c.get("completion_tokens") or 0 for c in row.get("llm_calls") or [])
    s["answer"] = answer
    return s


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs-dir", type=Path, default=RESULTS_DIR / "runs")
    ap.add_argument("--out-dir", type=Path, default=RESULTS_DIR / "scores")
    ap.add_argument("--questions", type=Path, default=QUESTION_SET)
    ap.add_argument("--extra-questions", type=Path, nargs="*",
                    default=[p for p in (RESULTS_DIR / "block-a-large.jsonl", RESULTS_DIR / "block-d2.jsonl",
                                         QUESTION_SET.parent / "block-c2-draft.jsonl") if p.exists()])
    ap.add_argument("--no-faithfulness", action="store_true")
    ap.add_argument("--concurrency", type=int, default=int(os.getenv("JUDGE_CONCURRENCY", "4")))
    args = ap.parse_args()

    args.out_dir.mkdir(parents=True, exist_ok=True)
    items = {x["id"]: x for x in read_jsonl(args.questions)}
    for extra in args.extra_questions:   # enlarged Block A (eval/sample_block_a.py), ids l001..., and Block D2
        items.update({x["id"]: x for x in read_jsonl(extra)})
    judge = Judge(args.out_dir / "judge_cache.jsonl")

    for run_file in sorted(args.runs_dir.glob("*.jsonl")):
        rows = [r for r in read_jsonl(run_file) if r["id"] in items]
        # Keep the last row per id (a resumed run may have retried errored items).
        rows = list({r["id"]: r for r in rows}.values())
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            scored = list(pool.map(lambda r: score_row(judge, r, items[r["id"]]), rows))
        if not args.no_faithfulness:
            answered = [(r, items[r["id"]]) for r, s in zip(rows, scored)
                        if not r.get("error") and not s.get("declined")]
            faith = ragas_faithfulness(answered)
            for s in scored:
                s["faithfulness"] = faith.get(s["id"])
        write_jsonl(args.out_dir / run_file.name, scored)
        jf = sum(1 for s in scored if s.get("judge_failed"))
        print(f"scored {run_file.name}: {len(scored)} attempted, {sum(1 for s in scored if s['crashed'])} crashed, "
              f"{jf} with a judge failure (counted wrong)")
    if judge.failures:
        print(f"WARNING: {judge.failures} judge calls failed after retries; rerun the scorer to retry them (failures are not cached)")

    # Blind hand-check sheets (n = 100, A/B only, both arms): eval/handcheck.py.
    from eval.handcheck import build_sheets
    summary = build_sheets(args.out_dir, args.runs_dir, items)
    print(f"hand check: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
