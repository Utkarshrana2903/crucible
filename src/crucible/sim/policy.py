from __future__ import annotations

import hashlib
import math
import random
import re
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from crucible.sim.schemas import ActorRecord

CATALOG_CONTAINER_KEYS: tuple[str, ...] = (
    "items", "seats", "tickets", "bookings", "events",
    "results",
    "movies",
    "events",
    "shows",
    "stores",
    "products",
    "catalog",
    "orders",
    "deliveries",
    "records",
    "data",
)

ITEM_ID_KEYS: tuple[str, ...] = (
    "id",
    "movie_id",
    "event_id",
    "show_id",
    "store_id",
    "product_id",
    "sku_id",
    "order_id",
    "delivery_id",
    "item_id",
    "uuid",
)

ITEM_TITLE_KEYS: tuple[str, ...] = (
    "title",
    "name",
    "label",
    "product_name",
    "store_name",
    "event_name",
)

ITEM_TAG_KEYS: tuple[str, ...] = (
    "genres",
    "genre",
    "tags",
    "tag",
    "categories",
    "category",
    "cuisine",
    "type",
    "department",
    "city",
    "venue",
)

ITEM_PRICE_KEYS: tuple[str, ...] = (
    "price",
    "ticket_price",
    "min_price",
    "unit_price",
    "cost",
    "amount",
    "fee",
    "mrp",
)

ITEM_QUALITY_KEYS: tuple[str, ...] = (
    "avg_rating",
    "average_rating",
    "vote_average",
    "rating",
    "score",
)

DEFAULT_TAG_VOCABULARY: tuple[str, ...] = (
    "action",
    "comedy",
    "drama",
    "sci-fi",
    "thriller",
    "romance",
    "documentary",
    "music",
    "sports",
    "grocery",
    "snacks",
    "electronics",
)

ARCHETYPE_PROFILES: dict[str, dict[str, float]] = {
    "picky_critic": {
        "rating_bias": -0.65,
        "rating_spread": 0.35,
        "temperature": 0.16,
        "steps_min": 4.0,
        "steps_max": 9.0,
        "budget_mult": 1.10,
        "error_tolerance": 2.0,
        "latency_sla_ms": 1400.0,
    },
    "casual_explorer": {
        "rating_bias": 0.45,
        "rating_spread": 0.55,
        "temperature": 0.55,
        "steps_min": 3.0,
        "steps_max": 8.0,
        "budget_mult": 1.00,
        "error_tolerance": 3.0,
        "latency_sla_ms": 1800.0,
    },
    "power_user": {
        "rating_bias": 0.10,
        "rating_spread": 0.45,
        "temperature": 0.28,
        "steps_min": 8.0,
        "steps_max": 16.0,
        "budget_mult": 1.45,
        "error_tolerance": 4.0,
        "latency_sla_ms": 2200.0,
    },
    "impatient_browser": {
        "rating_bias": -0.20,
        "rating_spread": 0.60,
        "temperature": 0.42,
        "steps_min": 2.0,
        "steps_max": 5.0,
        "budget_mult": 0.85,
        "error_tolerance": 1.0,
        "latency_sla_ms": 650.0,
    },
    "methodical_planner": {
        "rating_bias": 0.05,
        "rating_spread": 0.30,
        "temperature": 0.22,
        "steps_min": 6.0,
        "steps_max": 12.0,
        "budget_mult": 1.15,
        "error_tolerance": 3.0,
        "latency_sla_ms": 1600.0,
    },
}

REVIEW_TEMPLATES: dict[str, dict[str, tuple[str, ...]]] = {
    "picky_critic": {
        "high": (
            "{title} actually earns its reputation — tight execution and strong craft.",
            "Rare standout: {title} held up from start to finish.",
        ),
        "mid": (
            "{title} has decent moments, though the pacing and details feel uneven.",
            "Passable overall, but {title} falls short of its potential.",
        ),
        "low": (
            "Disappointed by {title}; weak execution and not worth the time.",
            "{title} missed the mark completely for my taste.",
        ),
    },
    "casual_explorer": {
        "high": (
            "Really enjoyed {title}! Easy pick and would definitely come back for more.",
            "Super fun experience with {title}, glad I stumbled onto it.",
        ),
        "mid": (
            "{title} was pretty good — solid option when browsing around.",
            "Nice enough pick; {title} kept me entertained.",
        ),
        "low": (
            "{title} wasn't really my vibe, moving on to something else.",
            "Not quite what I was looking for with {title}.",
        ),
    },
    "default": {
        "high": (
            "Great experience with {title}; met all expectations.",
            "Strong pick — {title} delivered exactly what I wanted.",
        ),
        "mid": (
            "{title} was okay overall with a mix of pros and cons.",
            "Average experience with {title}.",
        ),
        "low": (
            "{title} did not meet expectations.",
            "Wouldn't pick {title} again.",
        ),
    },
}


class DecisionSource(StrEnum):
    """Tracks which tier of the 3-tier pyramid produced a behavioral decision."""

    PARAMETRIC = "parametric"
    CACHED = "cached"
    LLM = "llm"


class PolicyDecision(BaseModel):
    """Structured output of any high-level actor decision (reused by Tier 1, 2, and 3)."""

    decision_type: str
    value: Any = None
    score: float | None = None
    source: DecisionSource = DecisionSource.PARAMETRIC
    rationale: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


def extract_catalog_items(payload: Any) -> list[dict[str, Any]]:
    """Generically extract item dictionaries from any REST catalog/listing response."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]

    if not isinstance(payload, dict):
        return []

    for key in CATALOG_CONTAINER_KEYS:
        val = payload.get(key)
        if isinstance(val, list):
            dicts = [item for item in val if isinstance(item, dict)]
            if dicts or not val:
                return dicts
        elif isinstance(val, dict):
            nested = extract_catalog_items(val)
            if nested:
                return nested

    # Fallback: first list-of-dicts value anywhere at top level
    for val in payload.values():
        if isinstance(val, list) and val and all(isinstance(x, dict) for x in val[:3]):
            return [item for item in val if isinstance(item, dict)]

    return []


def extract_item_id(item: dict[str, Any]) -> Any:
    """Extract a canonical identifier from a catalog item dictionary."""
    for key in ITEM_ID_KEYS:
        if item.get(key) is not None:
            return item[key]
    return None


def extract_item_title(item: dict[str, Any]) -> str:
    """Extract a human-readable title/name from a catalog item dictionary."""
    for key in ITEM_TITLE_KEYS:
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    item_id = extract_item_id(item)
    return f"Item #{item_id}" if item_id is not None else "this item"


def _normalize_tag_tokens(raw: Any) -> list[str]:
    tokens: list[str] = []
    if isinstance(raw, str):
        # Handles comma-, pipe- (MovieLens/Sieve), and slash-delimited genre/tag strings
        for piece in re.split(r"[,|;/]+", raw):
            cleaned = piece.strip().lower()
            if cleaned and cleaned not in {"(no genres listed)", "none", "n/a"}:
                tokens.append(cleaned)
    elif isinstance(raw, list):
        for elem in raw:
            if isinstance(elem, str):
                tokens.extend(_normalize_tag_tokens(elem))
            elif isinstance(elem, dict):
                for name_key in ("name", "label", "slug", "title", "genre", "tag"):
                    if isinstance(elem.get(name_key), str):
                        tokens.extend(_normalize_tag_tokens(elem[name_key]))
                        break
    elif isinstance(raw, dict):
        for name_key in ("name", "label", "slug", "title"):
            if isinstance(raw.get(name_key), str):
                tokens.extend(_normalize_tag_tokens(raw[name_key]))
                break
    return tokens


def extract_item_tags(item: dict[str, Any]) -> list[str]:
    """Extract normalized lowercase category/genre/tag tokens from a catalog item."""
    seen: list[str] = []
    for key in ITEM_TAG_KEYS:
        if key not in item:
            continue
        for tok in _normalize_tag_tokens(item[key]):
            if tok not in seen:
                seen.append(tok)
    return seen


def extract_item_price(item: dict[str, Any]) -> float | None:
    """Extract a numeric price/cost field if present."""
    for key in ITEM_PRICE_KEYS:
        val = item.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
            return float(val)
    return None


def extract_item_quality(item: dict[str, Any]) -> float | None:
    """Extract a normalized [0.0, 1.0] baseline quality/rating hint if present."""
    for key in ITEM_QUALITY_KEYS:
        val = item.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
            fval = float(val)
            if fval <= 1.0:
                return fval
            if fval <= 5.0:
                return fval / 5.0
            if fval <= 10.0:
                return fval / 10.0
            if fval <= 100.0:
                return fval / 100.0
            return 1.0
    return None


def detect_archetype(persona_id: str) -> str:
    """Match a persona_id (e.g., `user_picky_critic`) to a known behavioral archetype."""
    low = persona_id.lower()
    for archetype in ARCHETYPE_PROFILES:
        if archetype in low:
            return archetype
    return "casual_explorer"


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


class BehavioralPolicyEngine:
    """Deterministic, seeded Tier 1 behavioral engine producing reproducible, heterogeneous actor decisions."""

    def __init__(self, *, default_budget_base: float = 1000.0) -> None:
        self.default_budget_base = default_budget_base
        self._actor_rngs: dict[str, random.Random] = {}

    def _get_rng(self, record: ActorRecord) -> random.Random:
        """Return an isolated per-actor Random stream immune to async scheduling order."""
        rng = self._actor_rngs.get(record.actor_id)
        if rng is None:
            rng = random.Random(record.rng_seed)
            self._actor_rngs[record.actor_id] = rng
        return rng

    def _derive_sub_rng(self, record: ActorRecord, namespace: str) -> random.Random:
        """Deterministic sub-stream for idempotent initialization independent of call order."""
        raw = f"{record.rng_seed}::{record.actor_id}::{namespace}".encode("utf-8")
        sub_seed = int.from_bytes(hashlib.sha256(raw).digest()[:4], "big")
        return random.Random(sub_seed)

    def reset_actor_rng(self, actor_id: str) -> None:
        self._actor_rngs.pop(actor_id, None)

    def ensure_preferences(
        self,
        record: ActorRecord,
        *,
        catalog_items: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Deterministically initialize preference vectors & session parameters for an actor."""
        archetype = detect_archetype(record.persona_id)
        profile = ARCHETYPE_PROFILES[archetype]
        init_rng = self._derive_sub_rng(record, "init_preferences")

        # Extract live tag vocabulary from catalog if available, else default vocabulary
        vocab: list[str] = []
        observed_prices: list[float] = []
        if catalog_items:
            for item in catalog_items:
                for tag in extract_item_tags(item):
                    if tag not in vocab:
                        vocab.append(tag)
                price = extract_item_price(item)
                if price is not None and price > 0:
                    observed_prices.append(price)

        vocab = sorted(vocab) if vocab else list(DEFAULT_TAG_VOCABULARY)

        prefs = dict(record.preferences)
        prefs.setdefault("archetype", archetype)

        if not prefs.get("preferred_tags"):
            pool = list(vocab)
            init_rng.shuffle(pool)
            n_pref = min(len(pool), init_rng.randint(2, 3))
            preferred = pool[:n_pref]
            remaining = pool[n_pref:]
            n_dislike = min(len(remaining), init_rng.randint(1, 2))
            disliked = remaining[:n_dislike]
            prefs["preferred_tags"] = preferred
            prefs["disliked_tags"] = disliked

        if "budget_ceiling" not in prefs:
            price_sens = float(record.traits.get("price_sensitivity", 0.5))
            if observed_prices:
                sorted_p = sorted(observed_prices)
                median_price = sorted_p[len(sorted_p) // 2]
                base = max(median_price * 2.5, 10.0)
            else:
                base = self.default_budget_base
            # Higher price_sensitivity -> tighter budget ceiling
            sensitivity_factor = 1.45 - 0.90 * _clamp(price_sens, 0.0, 1.0)
            jitter = init_rng.uniform(0.85, 1.15)
            prefs["budget_ceiling"] = round(base * profile["budget_mult"] * sensitivity_factor * jitter, 2)

        if "rating_bias" not in prefs:
            pickiness = float(record.traits.get("pickiness", 0.5))
            # Combine archetype baseline with trait pickiness
            bias = profile["rating_bias"] - 0.45 * (pickiness - 0.5)
            prefs["rating_bias"] = round(bias, 3)

        prefs.setdefault("rating_spread", profile["rating_spread"])

        if "target_session_steps" not in prefs:
            activity = float(record.traits.get("activity_rate", 0.5))
            lo = int(profile["steps_min"])
            hi = int(profile["steps_max"])
            scaled = lo + round((hi - lo) * _clamp(activity, 0.0, 1.0))
            prefs["target_session_steps"] = max(1, scaled)

        if "latency_sla_ms" not in prefs:
            impatience = float(record.traits.get("impatience", 0.5))
            sla = profile["latency_sla_ms"] * (1.25 - 0.55 * _clamp(impatience, 0.0, 1.0))
            prefs["latency_sla_ms"] = round(max(250.0, sla), 1)

        if "error_tolerance" not in prefs:
            impatience = float(record.traits.get("impatience", 0.5))
            tol = int(round(profile["error_tolerance"] * (1.2 - 0.5 * _clamp(impatience, 0.0, 1.0))))
            prefs["error_tolerance"] = max(1, tol)

        record.preferences = prefs
        return prefs

    def score_item(
        self,
        record: ActorRecord,
        item: dict[str, Any],
        *,
        catalog_items: list[dict[str, Any]] | None = None,
    ) -> float:
        """Compute a bounded [0.0, 1.0] personal affinity score for a live catalog item."""
        prefs = self.ensure_preferences(record, catalog_items=catalog_items)
        preferred = {t.lower() for t in prefs.get("preferred_tags", [])}
        disliked = {t.lower() for t in prefs.get("disliked_tags", [])}
        item_tags = set(extract_item_tags(item))

        pickiness = float(record.traits.get("pickiness", 0.5))
        price_sens = float(record.traits.get("price_sensitivity", 0.5))

        # 1. Preference vector tag alignment
        score = 0.50
        if item_tags and (preferred or disliked):
            pref_hits = len(item_tags & preferred)
            dislike_hits = len(item_tags & disliked)
            if pref_hits > 0:
                score += min(0.38, 0.24 + 0.10 * (pref_hits - 1))
            if dislike_hits > 0:
                score -= min(0.40, 0.25 + 0.10 * (dislike_hits - 1))
            if pref_hits == 0 and dislike_hits == 0:
                # Picky actors penalize neutral/non-matching items
                score -= 0.14 * pickiness

        # 2. Baseline catalog quality / rating signal
        quality = extract_item_quality(item)
        if quality is not None:
            score += (quality - 0.60) * 0.25

        # 3. Price vs. actor budget ceiling
        price = extract_item_price(item)
        budget = float(prefs.get("budget_ceiling", self.default_budget_base))
        if price is not None and budget > 0:
            ratio = price / budget
            if ratio > 1.0:
                # Over budget -> steep penalty scaled by price sensitivity
                score -= min(0.55, (ratio - 1.0) * (0.45 + 0.55 * price_sens) + 0.20 * price_sens)
            elif ratio < 0.4:
                score += 0.08 * price_sens

        # 4. Pickiness shifts overall strictness slightly downward
        score -= 0.10 * (pickiness - 0.5)

        return round(_clamp(score, 0.02, 0.99), 4)

    def select_item(
        self,
        record: ActorRecord,
        items: list[dict[str, Any]],
        *,
        exclude_ids: set[Any] | None = None,
    ) -> PolicyDecision:
        """Select a live catalog item using temperature-scaled affinity sampling."""
        if not items:
            return PolicyDecision(
                decision_type="select_item",
                value=None,
                score=None,
                rationale="Catalog is empty.",
            )

        self.ensure_preferences(record, catalog_items=items)
        excluded = exclude_ids or set()
        candidates = [
            item for item in items if extract_item_id(item) not in excluded
        ]
        if not candidates:
            candidates = list(items)

        scored: list[tuple[dict[str, Any], float]] = [
            (item, self.score_item(record, item, catalog_items=items))
            for item in candidates
        ]

        archetype = str(record.preferences.get("archetype", "casual_explorer"))
        base_temp = ARCHETYPE_PROFILES.get(archetype, ARCHETYPE_PROFILES["casual_explorer"])["temperature"]
        exploration = float(record.traits.get("exploration_rate", 0.5))
        pickiness = float(record.traits.get("pickiness", 0.5))
        # High exploration flattens weights; high pickiness sharpens focus on top affinity items
        temperature = _clamp(base_temp * (0.65 + 0.85 * exploration) * (1.25 - 0.55 * pickiness), 0.08, 1.0)

        max_s = max(s for _, s in scored)
        weights = [math.exp((s - max_s) / temperature) for _, s in scored]
        total_w = sum(weights)

        rng = self._get_rng(record)
        pick_r = rng.random() * total_w
        cumulative = 0.0
        chosen_item, chosen_score = scored[-1]
        for (item, s), w in zip(scored, weights, strict=True):
            cumulative += w
            if pick_r <= cumulative:
                chosen_item, chosen_score = item, s
                break

        item_id = extract_item_id(chosen_item)
        return PolicyDecision(
            decision_type="select_item",
            value=chosen_item,
            score=chosen_score,
            source=DecisionSource.PARAMETRIC,
            rationale=(
                f"Selected '{extract_item_title(chosen_item)}' (affinity={chosen_score:.2f}, "
                f"archetype={archetype}, temp={temperature:.2f})."
            ),
            metadata={
                "item_id": item_id,
                "candidate_count": len(candidates),
                "matched_tags": sorted(
                    set(extract_item_tags(chosen_item))
                    & {t.lower() for t in record.preferences.get("preferred_tags", [])}
                ),
            },
        )

    def choose_rating(
        self,
        record: ActorRecord,
        item: dict[str, Any],
        *,
        min_rating: float = 1.0,
        max_rating: float = 5.0,
        step: float = 0.5,
    ) -> PolicyDecision:
        """Compute a persona-grounded rating quantized to `step` within `[min_rating, max_rating]`."""
        prefs = self.ensure_preferences(record)
        affinity = self.score_item(record, item)
        bias = float(prefs.get("rating_bias", 0.0))
        spread = float(prefs.get("rating_spread", 0.45))

        rng = self._get_rng(record)
        span = max_rating - min_rating
        raw_rating = min_rating + affinity * span + bias + rng.gauss(0.0, spread)
        clamped = _clamp(raw_rating, min_rating, max_rating)

        if step > 0:
            quantized = round((clamped - min_rating) / step) * step + min_rating
            quantized = round(_clamp(quantized, min_rating, max_rating), 2)
        else:
            quantized = round(clamped, 2)

        return PolicyDecision(
            decision_type="choose_rating",
            value=quantized,
            score=affinity,
            source=DecisionSource.PARAMETRIC,
            rationale=(
                f"Rated '{extract_item_title(item)}' {quantized}/{max_rating} "
                f"(affinity={affinity:.2f}, bias={bias:+.2f})."
            ),
            metadata={"item_id": extract_item_id(item), "min_rating": min_rating, "max_rating": max_rating},
        )

    def choose_quantity(
        self,
        record: ActorRecord,
        item: dict[str, Any],
        *,
        min_qty: int = 1,
        max_qty: int = 4,
    ) -> PolicyDecision:
        """Choose an order quantity or ticket count respecting budget and price sensitivity."""
        prefs = self.ensure_preferences(record)
        affinity = self.score_item(record, item)
        price = extract_item_price(item)
        budget = float(prefs.get("budget_ceiling", self.default_budget_base))
        price_sens = float(record.traits.get("price_sensitivity", 0.5))

        affordable_max = max_qty
        if price is not None and price > 0:
            affordable_max = max(min_qty, min(max_qty, int(budget // price)))

        rng = self._get_rng(record)
        if affordable_max <= min_qty:
            qty = min_qty
        else:
            # High affinity + lower price sensitivity increases probability of multi-unit orders
            desire = _clamp(affinity * (1.1 - 0.55 * price_sens) + rng.uniform(-0.15, 0.15), 0.0, 1.0)
            qty = min_qty + int(round(desire * (affordable_max - min_qty)))
            qty = max(min_qty, min(affordable_max, qty))

        return PolicyDecision(
            decision_type="choose_quantity",
            value=qty,
            score=affinity,
            source=DecisionSource.PARAMETRIC,
            rationale=f"Chose quantity={qty} (affordable_max={affordable_max}, price={price}).",
            metadata={"item_id": extract_item_id(item), "affordable_max": affordable_max},
        )

    def generate_review_text(
        self,
        record: ActorRecord,
        item: dict[str, Any],
        rating: float,
        *,
        max_rating: float = 5.0,
    ) -> PolicyDecision:
        """Generate a deterministic, persona-aligned short review text (Tier 1 baseline)."""
        prefs = self.ensure_preferences(record)
        archetype = str(prefs.get("archetype", "default"))
        ratio = rating / max_rating if max_rating > 0 else 0.5

        band = "high" if ratio >= 0.75 else ("low" if ratio <= 0.45 else "mid")
        bank = REVIEW_TEMPLATES.get(archetype, REVIEW_TEMPLATES["default"])
        templates = bank[band]

        rng = self._get_rng(record)
        text = rng.choice(templates).format(title=extract_item_title(item))
        return PolicyDecision(
            decision_type="generate_review_text",
            value=text,
            score=ratio,
            source=DecisionSource.PARAMETRIC,
            rationale=f"Selected {archetype}/{band} review template.",
            metadata={"band": band, "archetype": archetype},
        )

    def decide_continue_session(
        self,
        record: ActorRecord,
        *,
        steps_taken: int,
        consecutive_errors: int = 0,
        last_latency_ms: float = 0.0,
    ) -> PolicyDecision:
        """Decide whether an actor continues its session or abandons due to goals, errors, or latency."""
        prefs = self.ensure_preferences(record)
        target_steps = int(prefs.get("target_session_steps", 5))
        error_tol = int(prefs.get("error_tolerance", 2))
        latency_sla = float(prefs.get("latency_sla_ms", 1500.0))
        impatience = float(record.traits.get("impatience", 0.5))

        if steps_taken >= target_steps:
            return PolicyDecision(
                decision_type="continue_session",
                value=False,
                source=DecisionSource.PARAMETRIC,
                rationale=f"Completed target session length ({steps_taken}/{target_steps}).",
                metadata={"reason": "target_steps_reached"},
            )

        if consecutive_errors >= error_tol:
            return PolicyDecision(
                decision_type="continue_session",
                value=False,
                source=DecisionSource.PARAMETRIC,
                rationale=f"Abandoned after {consecutive_errors} consecutive errors (tolerance={error_tol}).",
                metadata={"reason": "error_tolerance_exceeded"},
            )

        if last_latency_ms > latency_sla:
            overload_ratio = (last_latency_ms - latency_sla) / max(latency_sla, 1.0)
            abandon_prob = _clamp(0.20 + 0.55 * impatience + 0.25 * overload_ratio, 0.05, 0.98)
            rng = self._get_rng(record)
            if rng.random() < abandon_prob:
                return PolicyDecision(
                    decision_type="continue_session",
                    value=False,
                    score=abandon_prob,
                    source=DecisionSource.PARAMETRIC,
                    rationale=(
                        f"Abandoned due to high latency ({last_latency_ms:.0f} ms > SLA {latency_sla:.0f} ms, "
                        f"p_abandon={abandon_prob:.2f})."
                    ),
                    metadata={"reason": "latency_abandonment"},
                )

        return PolicyDecision(
            decision_type="continue_session",
            value=True,
            source=DecisionSource.PARAMETRIC,
            rationale=f"Continuing session (step {steps_taken}/{target_steps}).",
            metadata={"reason": "continue"},
        )

    def choose_next_action(
        self,
        record: ActorRecord,
        allowed_actions: list[str],
        *,
        completed_actions: set[str] | None = None,
    ) -> PolicyDecision:
        """Choose the next permitted action for an actor, biasing toward unvisited actions."""
        if not allowed_actions:
            return PolicyDecision(
                decision_type="choose_next_action",
                value=None,
                rationale="No permitted actions available.",
            )

        self.ensure_preferences(record)
        done = completed_actions or set()
        exploration = float(record.traits.get("exploration_rate", 0.5))

        weights: list[float] = []
        for action in allowed_actions:
            if action in done:
                weights.append(0.35 + 0.40 * (1.0 - exploration))
            else:
                weights.append(1.0 + 0.80 * exploration)

        rng = self._get_rng(record)
        total_w = sum(weights)
        r = rng.random() * total_w
        acc = 0.0
        chosen = allowed_actions[-1]
        for action, w in zip(allowed_actions, weights, strict=True):
            acc += w
            if r <= acc:
                chosen = action
                break

        return PolicyDecision(
            decision_type="choose_next_action",
            value=chosen,
            source=DecisionSource.PARAMETRIC,
            rationale=f"Selected action '{chosen}' from {len(allowed_actions)} permitted action(s).",
            metadata={"was_completed": chosen in done},
        )