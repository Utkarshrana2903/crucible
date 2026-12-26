import asyncio
from pathlib import Path
from typing import Any

import pytest

from crucible.core.graph_schema import (
    AuthRequirement,
    AuthSchemeType,
    CanonicalAPIGraph,
    ChaosMetadata,
    DiscoveryLayer,
    EndpointNode,
    HTTPMethod,
    RepoMetadata,
    SourceProvenance,
)
from crucible.sim.intelligence import (
    LLMItemSelection,
    LLMReviewOutput,
    SimIntelligenceCache,
    SimIntelligenceSidecar,
)
from crucible.sim.policy import BehavioralPolicyEngine, DecisionSource
from crucible.sim.roles import infer_role_catalog
from crucible.sim.schemas import ActorRecord
from crucible.sim.workflows import synthesize_default_workflows


def _actor(actor_id: str = "user_0001", seed: int = 4201) -> ActorRecord:
    return ActorRecord(
        actor_id=actor_id,
        role="user",
        persona_id="user_picky_critic",
        credentials_ref=f"vault://run_test/{actor_id}",
        traits={"pickiness": 0.85, "impatience": 0.3, "activity_rate": 0.6, "price_sensitivity": 0.4, "exploration_rate": 0.2},
        preferences={"preferred_tags": ["sci-fi"], "disliked_tags": ["romance"]},
        rng_seed=seed,
    )


def _sample_items() -> list[dict[str, Any]]:
    return [
        {"movie_id": 101, "title": "Interstellar", "genres": "Sci-Fi|Drama"},
        {"movie_id": 202, "title": "The Proposal", "genres": "Comedy|Romance"},
    ]


class _FakeLLMClient:
    def __init__(self, *, fail: bool = False, delay: float = 0.0, hallucinate_id: bool = False) -> None:
        self.fail = fail
        self.delay = delay
        self.hallucinate_id = hallucinate_id
        self.calls = 0
        self.in_flight = 0
        self.peak_in_flight = 0

    async def complete_structured(self, *, response_model: type, **kwargs: Any) -> Any:
        self.calls += 1
        self.in_flight += 1
        self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
        try:
            if self.delay > 0:
                await asyncio.sleep(self.delay)
            if self.fail:
                raise RuntimeError("Ollama offline")
            if response_model is LLMItemSelection:
                return LLMItemSelection(
                    selected_item_id="999999" if self.hallucinate_id else "101",
                    rationale="Matches sci-fi preference.",
                )
            if response_model is LLMReviewOutput:
                return LLMReviewOutput(review_text="Interstellar delivers tight sci-fi craft.")
            raise AssertionError(f"Unexpected response_model: {response_model}")
        finally:
            self.in_flight -= 1


@pytest.mark.asyncio
async def test_sidecar_runs_pure_tier1_when_llm_ratio_is_zero(tmp_path: Path) -> None:
    fake_llm = _FakeLLMClient()
    sidecar = SimIntelligenceSidecar(
        policy=BehavioralPolicyEngine(),
        cache_path=tmp_path / "sim_cache.json",
        llm_ratio=0.0,
        llm_client=fake_llm,
    )
    a = _actor()
    sel = await sidecar.select_item(a, _sample_items())
    rev = await sidecar.generate_review_text(a, sel.value, 4.5)

    assert sel.source == DecisionSource.PARAMETRIC
    assert rev.source == DecisionSource.PARAMETRIC
    assert fake_llm.calls == 0
    assert sidecar.stats().tier1_parametric_decisions == 2
    assert sidecar.stats().tier3_llm_decisions == 0


@pytest.mark.asyncio
async def test_sidecar_tier3_single_slot_budget_and_tier2_writeback_cache(tmp_path: Path) -> None:
    cache_path = tmp_path / "sim_cache.json"
    fake_llm = _FakeLLMClient(delay=0.02)
    sidecar = SimIntelligenceSidecar(
        policy=BehavioralPolicyEngine(),
        cache_path=cache_path,
        llm_ratio=1.0,
        llm_budget=2,  # Only 2 live LLM calls allowed
        llm_client=fake_llm,
    )

    items = _sample_items()
    actors = [_actor(f"user_{i:04d}", seed=100 + i) for i in range(4)]

    # Run 4 concurrent review decisions: budget caps live LLM to 2 and semaphore caps concurrency to 1
    results = await asyncio.gather(
        *(sidecar.generate_review_text(a, items[0], 4.5) for a in actors)
    )
    sidecar.save_cache()

    assert fake_llm.calls == 2
    assert fake_llm.peak_in_flight == 1  # Strictly single-slot for 4 GB VRAM
    assert sum(1 for r in results if r.source == DecisionSource.LLM) == 2
    assert cache_path.is_file()

    # Subsequent run with llm_ratio=0.0 reuses the Tier 2 write-back cache at 0 runtime cost
    reloaded_sidecar = SimIntelligenceSidecar(
        policy=BehavioralPolicyEngine(),
        cache_path=cache_path,
        llm_ratio=0.0,
    )
    cached_dec = await reloaded_sidecar.generate_review_text(_actor("user_0099", seed=999), items[0], 4.5)
    assert cached_dec.source == DecisionSource.CACHED
    assert "Interstellar" in cached_dec.value
    assert reloaded_sidecar.stats().tier2_cached_decisions == 1


@pytest.mark.asyncio
async def test_sidecar_circuit_breaker_and_hallucination_guard_fallback_to_tier1(tmp_path: Path) -> None:
    # 1. Hallucinated item_id is rejected and falls back cleanly to Tier 1
    hallucinating = _FakeLLMClient(hallucinate_id=True)
    sidecar_h = SimIntelligenceSidecar(
        policy=BehavioralPolicyEngine(),
        llm_ratio=1.0,
        llm_budget=5,
        llm_client=hallucinating,
    )
    dec = await sidecar_h.select_item(_actor(), _sample_items())
    assert dec.source == DecisionSource.PARAMETRIC
    assert dec.value["movie_id"] in {101, 202}
    assert sidecar_h.stats().llm_fallbacks == 1

    # 2. Offline Ollama trips circuit breaker after 2 failures; remaining calls skip LLM immediately
    offline = _FakeLLMClient(fail=True)
    sidecar_off = SimIntelligenceSidecar(
        policy=BehavioralPolicyEngine(),
        llm_ratio=1.0,
        llm_budget=10,
        max_consecutive_failures=2,
        llm_client=offline,
    )
    for i in range(5):
        res = await sidecar_off.generate_review_text(_actor(f"u_{i}", seed=500 + i), _sample_items()[0], 3.0)
        assert res.source == DecisionSource.PARAMETRIC
    assert offline.calls == 2
    assert sidecar_off.stats().circuit_open is True


def test_workflow_synthesis_prioritizes_catalog_reads_and_skips_media_proxies() -> None:
    prov = SourceProvenance(layer=DiscoveryLayer.OPENAPI, file_path="openapi.json")
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="sieve", repo_path="/tmp/sieve", target_base_url="http://localhost:8000"),
        endpoints=[
            EndpointNode(id="GET:/api/v1/events", method=HTTPMethod.GET, path="/api/v1/events", provenance=prov),
            EndpointNode(id="GET:/api/v1/media/tmdb", method=HTTPMethod.GET, path="/api/v1/media/tmdb", provenance=prov),
            EndpointNode(id="GET:/api/v1/movies", method=HTTPMethod.GET, path="/api/v1/movies", provenance=prov),
            EndpointNode(
                id="PUT:/api/v1/ratings",
                method=HTTPMethod.PUT,
                path="/api/v1/ratings",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                chaos=ChaosMetadata(is_write=True),
                provenance=prov,
            ),
            EndpointNode(
                id="POST:/api/v1/events",
                method=HTTPMethod.POST,
                path="/api/v1/events",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
                chaos=ChaosMetadata(is_write=True),
                provenance=prov,
            ),
        ],
    )
    roles = infer_role_catalog(graph)
    wf_catalog = synthesize_default_workflows(graph, roles)
    wf = wf_catalog.workflows[0]
    action_paths = [roles.actions[s.action].path for s in wf.steps]

    assert "/api/v1/media/tmdb" not in action_paths
    assert action_paths[0] == "/api/v1/movies"
    assert "/api/v1/ratings" in action_paths