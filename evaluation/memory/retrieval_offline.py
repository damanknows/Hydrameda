"""Offline retrieval check: does Hydrameda's lesson retrieval find the right lesson? No model calls.

Stores the 20 sample lessons of ``lesson_bank.py`` in a temporary KnowledgeStore beside the four
built-in seed records, then runs each related task prompt through the same steps the graph uses:

* keywords: ``re.findall(r"\\b[A-Za-z_][A-Za-z0-9_]{2,}\\b", prompt)[:15]`` (graph.py node_spec_analyzer)
* intent: ``ConstraintCompiler.compile(prompt)``
* ``ExperienceRetriever(store).retrieve(intent, task_keywords=keywords)``; top_k_lessons=2 is what
  reaches the architect prompt.

Settings measured:
* provenance ``pipeline``: the outcome Hydrameda's ExperienceExtractor stamps on a lesson from a
  failed attempt (VERIFICATION_FAILURE). Shows whether such a lesson can reach a later prompt at all.
* provenance ``trusted``: the same lessons marked VERIFIED_SUCCESS, so the trust filter passes them and
  only matching and ranking are measured.
* keywords ``graph15`` (as the graph does) and ``all`` (every token of the prompt).

Usage: python -m evaluation.memory.retrieval_offline [--out PATH]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from evaluation.memory.lesson_bank import LESSONS, SampleLesson
from experience_engine import (
    ExecutionOutcome,
    ExperienceRetriever,
    KnowledgeCategory,
    KnowledgeRecord,
    KnowledgeStore,
    ProvenanceRecord,
    ReusePolicy,
)
from intent_engine import ConstraintCompiler

SEED_IDS = {"SKILL-CRYPTO-HMAC", "SKILL-PYTHON-IMPORT", "LESSON-ANTI-JWT", "LESSON-ANTI-STUB"}


def to_record(lesson: SampleLesson, outcome: ExecutionOutcome) -> KnowledgeRecord:
    return KnowledgeRecord(
        knowledge_id=f"SAMPLE-{lesson.lid}",
        category=KnowledgeCategory.LESSON,
        title=lesson.title,
        description=lesson.description,
        procedure=list(lesson.procedure),
        provenance=ProvenanceRecord(source_task_id=f"sample-{lesson.lid}", outcome=outcome),
        evidence=f"sample lesson {lesson.lid} ({lesson.bug_type}), written for the offline retrieval check",
        confidence=0.9,
        applicability=list(lesson.tags),
        reuse_policy=ReusePolicy.FAILURE_WARNING,
    )


def keywords_for(prompt: str, mode: str) -> list[str]:
    toks = re.findall(r"\b[A-Za-z_][A-Za-z0-9_]{2,}\b", prompt)
    return toks[:15] if mode == "graph15" else toks


def run_setting(provenance: str, kw_mode: str) -> dict:
    outcome = ExecutionOutcome.VERIFICATION_FAILURE if provenance == "pipeline" else ExecutionOutcome.VERIFIED_SUCCESS
    with tempfile.TemporaryDirectory() as tmp:
        store = KnowledgeStore(storage_path=Path(tmp) / "store.json")  # empty -> seeds added
        for lesson in LESSONS:
            assert store.add_record(to_record(lesson, outcome)), lesson.lid
        retriever = ExperienceRetriever(store=store)

        rows = []
        for lesson in LESSONS:
            for kind in ("near", "far"):
                prompt = getattr(lesson, kind)
                intent = ConstraintCompiler.compile(prompt)
                kws = keywords_for(prompt, kw_mode)
                full = retriever.retrieve(intent=intent, task_keywords=kws, top_k_skills=100, top_k_lessons=100)
                ranked = [r.knowledge_id for r in full.lessons]
                in_prompt = ranked[:2]
                target = f"SAMPLE-{lesson.lid}"
                rank = ranked.index(target) + 1 if target in ranked else None
                rows.append({
                    "lesson": lesson.lid, "kind": kind, "prompt": prompt, "rank": rank,
                    "candidates": len(ranked), "in_prompt": in_prompt,
                    "wrong_in_prompt": [k for k in in_prompt if k != target],
                })

    def summary(sel: list[dict]) -> dict:
        n = len(sel)
        return {
            "n": n,
            "hit_at_1": sum(r["rank"] == 1 for r in sel),
            "hit_at_2_reaches_prompt": sum(r["rank"] is not None and r["rank"] <= 2 for r in sel),
            "found_any_rank": sum(r["rank"] is not None for r in sel),
            "prompts_with_wrong_lesson": sum(bool(r["wrong_in_prompt"]) for r in sel),
            "prompts_with_seed_lesson": sum(any(k in SEED_IDS for k in r["in_prompt"]) for r in sel),
            "prompts_with_no_lesson": sum(not r["in_prompt"] for r in sel),
            "mean_candidates": round(sum(r["candidates"] for r in sel) / n, 1),
        }

    return {
        "provenance": provenance, "keywords": kw_mode,
        "all": summary(rows),
        "near": summary([r for r in rows if r["kind"] == "near"]),
        "far": summary([r for r in rows if r["kind"] == "far"]),
        "rows": rows,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=ROOT / "evaluation/memory/results/retrieval_offline.json")
    args = ap.parse_args()
    results = [run_setting(p, k) for p in ("pipeline", "trusted") for k in ("graph15", "all")]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    for res in results:
        for part in ("near", "far", "all"):
            s = res[part]
            print(f"{res['provenance']:8} {res['keywords']:7} {part:4} n={s['n']:2} "
                  f"hit@1={s['hit_at_1']:2} hit@2={s['hit_at_2_reaches_prompt']:2} "
                  f"found={s['found_any_rank']:2} wrong_in_prompt={s['prompts_with_wrong_lesson']:2} "
                  f"seed_in_prompt={s['prompts_with_seed_lesson']:2} none={s['prompts_with_no_lesson']:2} "
                  f"cands={s['mean_candidates']}")


if __name__ == "__main__":
    main()
