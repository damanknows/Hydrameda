"""Hydrameda Experience Engine: Structured Experience & Skill Retriever.

Retrieves vetted skills, lessons, and repository architectural context for a task.
Applies relevance filtering and provenance tracking, formatting the results into
strictly segregated, non-authoritative advisory categories.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from intent_engine.models import StructuredIntent

from .knowledge_store import KnowledgeStore
from .models import ExecutionOutcome, KnowledgeCategory, KnowledgeRecord

# Curated records shipped with the code (KnowledgeStore._seed_default_knowledge). They were written
# and reviewed by people, so they are retrievable even when they describe a failure.
CURATED_RECORD_IDS = frozenset({"SKILL-CRYPTO-HMAC", "SKILL-PYTHON-IMPORT", "LESSON-ANTI-JWT", "LESSON-ANTI-STUB"})


def is_trusted_record(rec: KnowledgeRecord) -> bool:
    """Task-derived knowledge reaches later prompts only if its task was verified."""
    return rec.knowledge_id in CURATED_RECORD_IDS or rec.provenance.outcome == ExecutionOutcome.VERIFIED_SUCCESS


def _relevance(rec: KnowledgeRecord, keywords: list[str]) -> int:
    text = f"{rec.title} {rec.description} {' '.join(rec.applicability)}".lower()
    return sum(1 for k in {k.lower() for k in keywords} if k and k in text)
from .relevance_filter import RelevanceFilter


@dataclass
class RetrievedExperienceContext:
    """Segregated and vetted contextual memory prepared for the epistemic architect."""
    skills: list[KnowledgeRecord] = field(default_factory=list)
    lessons: list[KnowledgeRecord] = field(default_factory=list)
    rejected_items: list[str] = field(default_factory=list)

    def format_skills_section(self) -> str:
        """Formats vetted skills with provenance and advisory notices."""
        if not self.skills:
            return "- *No specific procedural skills retrieved for this domain.*"
        parts = []
        for s in self.skills:
            parts.append(s.format_for_prompt())
        return "\n\n".join(parts)

    def format_lessons_section(self) -> str:
        """Formats vetted failure lessons with provenance and advisory notices."""
        if not self.lessons:
            return "- *No specific failure warnings retrieved for this domain.*"
        parts = []
        for l in self.lessons:
            parts.append(l.format_for_prompt())
        return "\n\n".join(parts)


class ExperienceRetriever:
    """Coordinates skill and experience retrieval, relevance filtering, and context formatting."""

    def __init__(self, store: KnowledgeStore | None = None):
        self.store = store or KnowledgeStore()

    def retrieve(
        self,
        intent: StructuredIntent,
        task_keywords: list[str] | None = None,
        top_k_skills: int = 2,
        top_k_lessons: int = 2
    ) -> RetrievedExperienceContext:
        """Retrieves and filters skills and lessons relevant to the task intent."""
        # Extract keywords from prompt if not supplied
        if not task_keywords:
            task_keywords = re.findall(r"\b[A-Za-z0-9_\-]{3,}\b", intent.original_prompt)

        # 1. Query candidate skills
        candidate_skills = self.store.query(
            category=KnowledgeCategory.SKILL,
            tags=task_keywords,
            keywords=task_keywords
        )

        # 2. Query candidate lessons
        candidate_lessons = self.store.query(
            category=KnowledgeCategory.LESSON,
            tags=task_keywords,
            keywords=task_keywords
        )

        # 2b. Trust: knowledge from failed or unverified tasks never reaches a later prompt. Rank by
        # how many task keywords a record matches, then by confidence, so a specific verified lesson
        # is not crowded out by generic curated ones.
        def _rank(recs: list[KnowledgeRecord]) -> list[KnowledgeRecord]:
            kept = [r for r in recs if is_trusted_record(r)]
            return sorted(kept, key=lambda r: (_relevance(r, task_keywords or []),
                                               r.calculate_decayed_confidence()), reverse=True)
        candidate_skills = _rank(candidate_skills)
        candidate_lessons = _rank(candidate_lessons)

        # 3. Apply Relevance & Safety Filter (Hard Veto on prohibited concepts)
        vetted_skills, rejected_skills = RelevanceFilter.filter_knowledge_records(
            intent=intent,
            records=candidate_skills,
            task_keywords=task_keywords
        )
        vetted_lessons, rejected_lessons = RelevanceFilter.filter_knowledge_records(
            intent=intent,
            records=candidate_lessons,
            task_keywords=task_keywords
        )

        return RetrievedExperienceContext(
            skills=vetted_skills[:top_k_skills],
            lessons=vetted_lessons[:top_k_lessons],
            rejected_items=rejected_skills + rejected_lessons
        )
