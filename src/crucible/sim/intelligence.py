from __future__ import annotations

import asyncio
import hashlib
import random
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from crucible.config import CrucibleSettings
from crucible.core.llm_client import CrucibleLLMClient
from crucible.sim.policy import (
    BehavioralPolicyEngine,
    DecisionSource,
    PolicyDecision,
    detect_archetype,
    extract_item_id,
    extract_item_tags,
    extract_item_title,
)
from crucible.sim.schemas import ActorRecord


class LLMItemSelection(BaseModel):
    """Structured Tier 3 LLM output for selecting one grounded item from a live catalog."""

    selected_item_id: str
    rationale: str = ""


class LLMReviewOutput(BaseModel):
    """Structured Tier 3 LLM output for a short persona-consistent review."""

    review_text: str


class SimIntelligenceCache(BaseModel):
    """Tier 2 cached intelligence pool persisted to `.crucible/sim_cache.json`."""

    schema_version: str = "1.0.0"
    review_pools: dict[str, list[str]] = Field(default_factory=dict)
    selection_cache: dict[str, str] = Field(default_factory=dict)

    def save_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(indent=2), encoding="utf-8")

    @classmethod
    def load_json(cls, path: Path) -> SimIntelligenceCache:
        return cls.model_validate_json(path.read_text(encoding="utf-8"))


class IntelligenceStats(BaseModel):
    """Telemetry across the 3-tier zero-cost intelligence pyramid."""

    llm_ratio: float = 0.0
    llm_budget_limit: int = 20
    llm_budget_used: int = 0
    tier1_parametric_decisions: int = 0
    tier2_cached_decisions: int = 0
    tier3_llm_decisions: int = 0
    llm_fallbacks: int = 0
    circuit_open: bool = False
    cache_entries: int = 0


def _decision_roll(record: ActorRecord, decision_type: str, salt: str) -> float:
    raw = f"{record.rng_seed}::{record.actor_id}::{decision_type}::{salt}".encode("utf-8")
    val = int.from_bytes(hashlib.sha256(raw).digest()[:4], "big")
    return val / float(0xFFFFFFFF)


class SimIntelligenceSidecar:
    """Optional Tier 2 (cached pool) + Tier 3 (single-slot local LLM) decision sidecar.

    Never sits on the raw HTTP path. Applies `llm_ratio` strictly to eligible high-level
    behavioral decisions (`select_item`, `generate_review_text`) with a 1-slot VRAM semaphore,
    explicit call budget, and automatic circuit-breaker fallback to Tier 1 `BehavioralPolicyEngine`.
    """

    def __init__(
        self,
        *,
        policy: BehavioralPolicyEngine,
        cache_path: Path | None = None,
        llm_ratio: float = 0.0,
        llm_budget: int = 20,
        llm_timeout_seconds: float = 8.0,
        max_consecutive_failures: int = 2,
        llm_client: CrucibleLLMClient | None = None,
        settings: CrucibleSettings | None = None,
    ) -> None:
        if not (0.0 <= llm_ratio <= 1.0):
            raise ValueError(f"llm_ratio must be in [0.0, 1.0], got {llm_ratio}")
        self.policy = policy
        self.cache_path = cache_path
        self.llm_ratio = float(llm_ratio)
        self.llm_budget = max(0, int(llm_budget))
        self.llm_timeout_seconds = max(0.5, float(llm_timeout_seconds))
        self.max_consecutive_failures = max(1, int(max_consecutive_failures))

        self._llm_client: CrucibleLLMClient | None = llm_client
        self._settings = settings
        self._vram_sem = asyncio.Semaphore(1)  # Single-slot local inference guard (RTX 2050 4 GB)
        self._budget_lock = asyncio.Lock()

        if cache_path is not None and cache_path.is_file():
            try:
                self.cache = SimIntelligenceCache.load_json(cache_path)
            except Exception:
                self.cache = SimIntelligenceCache()
        else:
            self.cache = SimIntelligenceCache()

        self._tier1_count = 0
        self._tier2_count = 0
        self._tier3_count = 0
        self._budget_used = 0
        self._fallbacks = 0
        self._consecutive_failures = 0
        self._circuit_open = False
        self._cache_dirty = False

    def _get_llm_client(self) -> CrucibleLLMClient | None:
        if self._llm_client is not None:
            return self._llm_client
        if self._settings is None:
            return None
        # Allow local OpenAI-compatible endpoints (Ollama/llama.cpp) even with dummy/blank key
        is_local = any(
            h in self._settings.llm_base_url.lower()
            for h in ("localhost", "127.0.0.1", "0.0.0.0")
        )
        if not self._settings.llm_api_key and not is_local:
            return None
        self._llm_client = CrucibleLLMClient(settings=self._settings)
        return self._llm_client

    async def _reserve_llm_slot(self, record: ActorRecord, decision_type: str, salt: str) -> bool:
        if self.llm_ratio <= 0.0 or self._circuit_open or self.llm_budget <= 0:
            return False
        if _decision_roll(record, decision_type, salt) > self.llm_ratio:
            return False
        if self._get_llm_client() is None:
            self._fallbacks += 1
            return False
        async with self._budget_lock:
            if self._budget_used >= self.llm_budget or self._circuit_open:
                return False
            self._budget_used += 1
            return True

    def _record_llm_failure(self) -> None:
        self._fallbacks += 1
        self._consecutive_failures += 1
        if self._consecutive_failures >= self.max_consecutive_failures:
            self._circuit_open = True

    def _record_llm_success(self) -> None:
        self._consecutive_failures = 0

    def save_cache(self) -> None:
        if self.cache_path is not None and self._cache_dirty:
            self.cache.save_json(self.cache_path)
            self._cache_dirty = False

    def stats(self) -> IntelligenceStats:
        return IntelligenceStats(
            llm_ratio=self.llm_ratio,
            llm_budget_limit=self.llm_budget,
            llm_budget_used=self._budget_used,
            tier1_parametric_decisions=self._tier1_count,
            tier2_cached_decisions=self._tier2_count,
            tier3_llm_decisions=self._tier3_count,
            llm_fallbacks=self._fallbacks,
            circuit_open=self._circuit_open,
            cache_entries=(
                sum(len(v) for v in self.cache.review_pools.values())
                + len(self.cache.selection_cache)
            ),
        )

    async def select_item(
        self,
        record: ActorRecord,
        items: list[dict[str, Any]],
        *,
        exclude_ids: set[Any] | None = None,
    ) -> PolicyDecision:
        """Select a live catalog item using Tier 3 LLM (if eligible), Tier 2 cache, or Tier 1 policy."""
        if not items:
            self._tier1_count += 1
            return self.policy.select_item(record, items, exclude_ids=exclude_ids)

        excluded = exclude_ids or set()
        candidates = [it for it in items if extract_item_id(it) not in excluded] or list(items)
        # Bound candidate list sent to 3B local model so context stays compact (< 2K tokens)
        shortlist = candidates[:8]
        by_str_id = {str(extract_item_id(it)): it for it in shortlist if extract_item_id(it) is not None}

        archetype = detect_archetype(record.persona_id)
        prefs = self.policy.ensure_preferences(record, catalog_items=items)
        pref_tags = sorted(str(t) for t in prefs.get("preferred_tags", []))
        cand_sig = ",".join(sorted(by_str_id.keys()))
        cache_key = f"{archetype}::{'|'.join(pref_tags)}::{cand_sig}"

        # Tier 3: Optional live local LLM call (bounded by llm_ratio, budget, and 1-slot semaphore)
        if by_str_id and await self._reserve_llm_slot(record, "select_item", cand_sig):
            client = self._get_llm_client()
            if client is not None:
                compact_items = [
                    {
                        "id": str(extract_item_id(it)),
                        "title": extract_item_title(it),
                        "tags": extract_item_tags(it)[:4],
                    }
                    for it in shortlist
                ]
                try:
                    async with self._vram_sem:
                        out = await asyncio.wait_for(
                            client.complete_structured(
                                system_prompt=(
                                    "You are a simulated user picking one item from a live catalog. "
                                    "Return ONLY a valid selected_item_id from the provided list."
                                ),
                                user_prompt=(
                                    f"Persona: {archetype}\n"
                                    f"Preferred tags: {pref_tags}\n"
                                    f"Candidates: {compact_items}\n"
                                    "Pick the best matching item ID."
                                ),
                                response_model=LLMItemSelection,
                                temperature=0.2,
                            ),
                            timeout=self.llm_timeout_seconds,
                        )
                    chosen = by_str_id.get(str(out.selected_item_id).strip())
                    if chosen is not None:
                        self._record_llm_success()
                        self._tier3_count += 1
                        self.cache.selection_cache[cache_key] = str(out.selected_item_id).strip()
                        self._cache_dirty = True
                        return PolicyDecision(
                            decision_type="select_item",
                            value=chosen,
                            score=self.policy.score_item(record, chosen, catalog_items=items),
                            source=DecisionSource.LLM,
                            rationale=out.rationale or f"Tier 3 LLM selected item {out.selected_item_id}.",
                            metadata={"item_id": extract_item_id(chosen)},
                        )
                    # Hallucinated ID -> reject & fall back deterministically
                    self._record_llm_failure()
                except Exception:
                    self._record_llm_failure()

        # Tier 2: Check cached selection pool
        cached_id = self.cache.selection_cache.get(cache_key)
        if cached_id is not None and cached_id in by_str_id:
            chosen = by_str_id[cached_id]
            self._tier2_count += 1
            return PolicyDecision(
                decision_type="select_item",
                value=chosen,
                score=self.policy.score_item(record, chosen, catalog_items=items),
                source=DecisionSource.CACHED,
                rationale=f"Tier 2 cached selection for {archetype}.",
                metadata={"item_id": extract_item_id(chosen)},
            )

        # Tier 1: Parametric behavioral policy fallback
        self._tier1_count += 1
        return self.policy.select_item(record, items, exclude_ids=exclude_ids)

    async def generate_review_text(
        self,
        record: ActorRecord,
        item: dict[str, Any],
        rating: float,
        *,
        max_rating: float = 5.0,
    ) -> PolicyDecision:
        """Generate review text using Tier 3 LLM (if eligible), Tier 2 cached pool, or Tier 1 template."""
        archetype = detect_archetype(record.persona_id)
        ratio = rating / max_rating if max_rating > 0 else 0.5
        band = "high" if ratio >= 0.75 else ("low" if ratio <= 0.45 else "mid")
        title = extract_item_title(item)
        pool_key = f"{archetype}:{band}"

        # Tier 3: Optional live local LLM call
        if await self._reserve_llm_slot(record, "generate_review_text", f"{title}:{rating}"):
            client = self._get_llm_client()
            if client is not None:
                try:
                    async with self._vram_sem:
                        out = await asyncio.wait_for(
                            client.complete_structured(
                                system_prompt=(
                                    "Write a concise, natural 1-sentence user review matching the persona and rating."
                                ),
                                user_prompt=(
                                    f"Persona: {archetype}\n"
                                    f"Item: {title}\n"
                                    f"Rating: {rating}/{max_rating}\n"
                                    "Keep it under 180 characters."
                                ),
                                response_model=LLMReviewOutput,
                                temperature=0.4,
                            ),
                            timeout=self.llm_timeout_seconds,
                        )
                    cleaned = out.review_text.strip()
                    if cleaned:
                        self._record_llm_success()
                        self._tier3_count += 1
                        # Store template-normalized version in Tier 2 cache for future 0-cost reuse
                        tpl = cleaned.replace(title, "{title}")
                        pool = self.cache.review_pools.setdefault(pool_key, [])
                        if tpl not in pool and len(pool) < 25:
                            pool.append(tpl)
                            self._cache_dirty = True
                        return PolicyDecision(
                            decision_type="generate_review_text",
                            value=cleaned[:240],
                            score=ratio,
                            source=DecisionSource.LLM,
                            rationale=f"Tier 3 LLM generated {pool_key} review.",
                            metadata={"band": band, "archetype": archetype},
                        )
                    self._record_llm_failure()
                except Exception:
                    self._record_llm_failure()

        # Tier 2: Check pre-generated / write-back cached review pool
        cached_pool = self.cache.review_pools.get(pool_key)
        if cached_pool:
            rng = random.Random(record.rng_seed ^ hash(title))
            chosen_tpl = rng.choice(cached_pool)
            rendered = chosen_tpl.format(title=title) if "{title}" in chosen_tpl else chosen_tpl
            self._tier2_count += 1
            return PolicyDecision(
                decision_type="generate_review_text",
                value=rendered[:240],
                score=ratio,
                source=DecisionSource.CACHED,
                rationale=f"Tier 2 cached review from pool '{pool_key}'.",
                metadata={"band": band, "archetype": archetype},
            )

        # Tier 1: Parametric template fallback
        self._tier1_count += 1
        return self.policy.generate_review_text(record, item, rating, max_rating=max_rating)