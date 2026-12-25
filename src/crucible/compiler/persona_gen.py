from __future__ import annotations

from collections import Counter

from crucible.compiler.schemas import PersonaProfile
from crucible.core.graph_schema import CanonicalAPIGraph

IGNORED_PATH_SEGMENTS: frozenset[str] = frozenset(
    {"api", "v1", "v2", "v3", "health", "metrics", "docs", "openapi", "internal"}
)


def _extract_domain_tags(graph: CanonicalAPIGraph) -> list[str]:
    """Infer top domain tags from endpoint tags and path stems across any backend repo."""
    counts: Counter[str] = Counter()
    for ep in graph.endpoints:
        for tag in ep.tags:
            cleaned = tag.strip().lower()
            if cleaned and cleaned not in IGNORED_PATH_SEGMENTS:
                counts[cleaned] += 2
        for seg in ep.path.strip("/").split("/"):
            seg_low = seg.strip().lower()
            if (
                not seg_low
                or seg_low.startswith("{")
                or seg_low in IGNORED_PATH_SEGMENTS
            ):
                continue
            counts[seg_low] += 1
            break
    return [tag for tag, _count in counts.most_common(6)]


def _clamp01(value: float) -> float:
    return round(min(1.0, max(0.0, value)), 2)


def generate_personas(
    graph: CanonicalAPIGraph,
    *,
    count: int = 5,
) -> list[PersonaProfile]:
    """Generate stratified behavioral personas grounded in the target API's domain tags."""
    if count < 1:
        raise ValueError("Persona count must be at least 1.")

    domain_tags = _extract_domain_tags(graph)
    read_tags = domain_tags[:3] or ["browse", "read"]
    write_tags = domain_tags[1:4] or domain_tags[:3] or ["write", "state"]
    all_tags = domain_tags[:4] or ["general"]

    base_profiles = [
        PersonaProfile(
            id="persona_picky_critic",
            name="Picky Critic",
            archetype="selective_evaluator",
            description=(
                "High standards and skeptical of defaults. Inspects detail endpoints carefully "
                "and frequently gives low ratings or rejects mediocre options to counter LLM positivity bias."
            ),
            pickiness=0.85,
            fatigue_rate=0.45,
            impatience=0.30,
            max_steps=14,
            think_time_ms=500,
            preferred_tags=read_tags,
        ),
        PersonaProfile(
            id="persona_impatient_binger",
            name="Impatient Binger",
            archetype="fast_churner",
            description=(
                "Clicks rapidly with minimal think time, retries aggressively on slow responses, "
                "and abandons or switches flows quickly when encountering repetitive results or errors."
            ),
            pickiness=0.25,
            fatigue_rate=0.65,
            impatience=0.85,
            max_steps=10,
            think_time_ms=150,
            preferred_tags=all_tags,
        ),
        PersonaProfile(
            id="persona_cold_start_explorer",
            name="Cold-Start Explorer",
            archetype="onboarding_journey",
            description=(
                "Starts with zero history, browses discovery/seed endpoints, incrementally logs "
                "interactions, and checks whether personalized state adapts smoothly across rounds."
            ),
            pickiness=0.50,
            fatigue_rate=0.25,
            impatience=0.35,
            max_steps=16,
            think_time_ms=350,
            preferred_tags=all_tags,
        ),
        PersonaProfile(
            id="persona_methodical_power_user",
            name="Methodical Power User",
            archetype="stateful_crud",
            description=(
                "Exercises full create-read-update-delete lifecycles, verifies persistence on "
                "follow-up read endpoints, and sustains long multi-round sessions."
            ),
            pickiness=0.60,
            fatigue_rate=0.15,
            impatience=0.20,
            max_steps=18,
            think_time_ms=400,
            preferred_tags=write_tags,
        ),
        PersonaProfile(
            id="persona_adversarial_gremlin",
            name="Adversarial Gremlin",
            archetype="chaos_prober",
            description=(
                "Targets write endpoints with conflicting concurrent mutations, boundary payloads, "
                "replayed keys, and out-of-order calls to expose unhandled 5xxs and invariant breaks."
            ),
            pickiness=0.10,
            fatigue_rate=0.05,
            impatience=0.95,
            max_steps=12,
            think_time_ms=50,
            preferred_tags=write_tags,
        ),
    ]

    if count <= len(base_profiles):
        return base_profiles[:count]

    personas = list(base_profiles)
    idx = 0
    while len(personas) < count:
        template = base_profiles[idx % len(base_profiles)]
        variant_num = (len(personas) // len(base_profiles)) + 1
        delta = 0.05 * variant_num * (1 if idx % 2 == 0 else -1)
        personas.append(
            template.model_copy(
                update={
                    "id": f"{template.id}_{variant_num}",
                    "name": f"{template.name} #{variant_num}",
                    "pickiness": _clamp01(template.pickiness + delta),
                    "fatigue_rate": _clamp01(template.fatigue_rate - delta),
                    "impatience": _clamp01(template.impatience + (delta / 2)),
                }
            )
        )
        idx += 1

    return personas