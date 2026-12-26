from statistics import mean

from crucible.sim.policy import (
    BehavioralPolicyEngine,
    DecisionSource,
    extract_catalog_items,
    extract_item_id,
    extract_item_price,
    extract_item_tags,
)
from crucible.sim.schemas import ActorRecord


def _sample_sieve_movies() -> list[dict]:
    return [
        {"movie_id": 101, "title": "Interstellar", "genres": "Sci-Fi|Drama", "vote_average": 8.6},
        {"movie_id": 102, "title": "Arrival", "genres": "Sci-Fi|Thriller", "vote_average": 8.0},
        {"movie_id": 103, "title": "Blade Runner 2049", "genres": "Sci-Fi|Drama", "vote_average": 8.1},
        {"movie_id": 201, "title": "Wedding Crashers", "genres": "Comedy|Romance", "vote_average": 6.5},
        {"movie_id": 202, "title": "Crazy Rich Asians", "genres": "Comedy|Romance", "vote_average": 7.1},
        {"movie_id": 203, "title": "The Proposal", "genres": "Comedy|Romance", "vote_average": 6.7},
    ]


def _make_actor(
    actor_id: str,
    *,
    persona_id: str,
    rng_seed: int,
    traits: dict[str, float],
    preferences: dict | None = None,
) -> ActorRecord:
    return ActorRecord(
        actor_id=actor_id,
        role="user",
        persona_id=persona_id,
        credentials_ref=f"vault://run_test/{actor_id}",
        traits=traits,
        preferences=preferences or {},
        rng_seed=rng_seed,
    )


def test_fixed_seed_reproduces_identical_decisions_even_under_interleaved_order() -> None:
    movies = _sample_sieve_movies()

    def _run_sequence(interleave: bool) -> dict[str, list]:
        engine = BehavioralPolicyEngine()
        a1 = _make_actor(
            "user_0001",
            persona_id="user_picky_critic",
            rng_seed=4201,
            traits={"pickiness": 0.90, "impatience": 0.30, "activity_rate": 0.70, "price_sensitivity": 0.40, "exploration_rate": 0.20},
        )
        a2 = _make_actor(
            "user_0002",
            persona_id="user_casual_explorer",
            rng_seed=4202,
            traits={"pickiness": 0.20, "impatience": 0.25, "activity_rate": 0.60, "price_sensitivity": 0.60, "exploration_rate": 0.85},
        )

        out: dict[str, list] = {"user_0001": [], "user_0002": []}

        def _step(actor: ActorRecord, step_idx: int) -> None:
            sel = engine.select_item(actor, movies)
            assert sel.source == DecisionSource.PARAMETRIC
            rate = engine.choose_rating(actor, sel.value)
            rev = engine.generate_review_text(actor, sel.value, rate.value)
            cont = engine.decide_continue_session(actor, steps_taken=step_idx, last_latency_ms=120.0)
            out[actor.actor_id].append((extract_item_id(sel.value), rate.value, rev.value, cont.value))

        if interleave:
            for i in range(4):
                _step(a2, i)
                _step(a1, i)
        else:
            for i in range(4):
                _step(a1, i)
            for i in range(4):
                _step(a2, i)

        return out

    run_sequential = _run_sequence(interleave=False)
    run_interleaved = _run_sequence(interleave=True)
    assert run_sequential == run_interleaved


def test_behavioral_heterogeneity_critics_vs_explorers_and_preference_alignment() -> None:
    movies = _sample_sieve_movies()
    engine = BehavioralPolicyEngine()

    # 1. Critics rate measurably lower than casual explorers on identical items
    critic_ratings: list[float] = []
    explorer_ratings: list[float] = []
    for i in range(25):
        critic = _make_actor(
            f"critic_{i:02d}",
            persona_id="user_picky_critic",
            rng_seed=1000 + i,
            traits={"pickiness": 0.92, "impatience": 0.30, "activity_rate": 0.60, "price_sensitivity": 0.50, "exploration_rate": 0.15},
            preferences={"preferred_tags": ["sci-fi"], "disliked_tags": ["romance"]},
        )
        explorer = _make_actor(
            f"explorer_{i:02d}",
            persona_id="user_casual_explorer",
            rng_seed=2000 + i,
            traits={"pickiness": 0.15, "impatience": 0.20, "activity_rate": 0.60, "price_sensitivity": 0.50, "exploration_rate": 0.85},
            preferences={"preferred_tags": ["sci-fi"], "disliked_tags": ["romance"]},
        )
        for m in movies:
            critic_ratings.append(engine.choose_rating(critic, m).value)
            explorer_ratings.append(engine.choose_rating(explorer, m).value)

    assert mean(critic_ratings) + 0.8 < mean(explorer_ratings)

    # 2. Opposite taste vectors pick measurably different catalog items
    scifi_picks_for_scifi_fan = 0
    scifi_picks_for_romcom_fan = 0
    for i in range(30):
        scifi_fan = _make_actor(
            f"sf_{i:02d}",
            persona_id="user_methodical_planner",
            rng_seed=3000 + i,
            traits={"pickiness": 0.80, "impatience": 0.20, "activity_rate": 0.60, "price_sensitivity": 0.40, "exploration_rate": 0.15},
            preferences={"preferred_tags": ["sci-fi", "thriller"], "disliked_tags": ["romance", "comedy"]},
        )
        romcom_fan = _make_actor(
            f"rc_{i:02d}",
            persona_id="user_methodical_planner",
            rng_seed=4000 + i,
            traits={"pickiness": 0.80, "impatience": 0.20, "activity_rate": 0.60, "price_sensitivity": 0.40, "exploration_rate": 0.15},
            preferences={"preferred_tags": ["romance", "comedy"], "disliked_tags": ["sci-fi", "thriller"]},
        )
        sf_choice = engine.select_item(scifi_fan, movies).value
        rc_choice = engine.select_item(romcom_fan, movies).value
        if "sci-fi" in extract_item_tags(sf_choice):
            scifi_picks_for_scifi_fan += 1
        if "sci-fi" in extract_item_tags(rc_choice):
            scifi_picks_for_romcom_fan += 1

    assert scifi_picks_for_scifi_fan >= 24
    assert scifi_picks_for_romcom_fan <= 6


def test_impatient_browsers_abandon_faster_and_budget_bounds_quantities() -> None:
    engine = BehavioralPolicyEngine()

    impatient_abandons = 0
    patient_abandons = 0
    for i in range(30):
        imp = _make_actor(
            f"imp_{i:02d}",
            persona_id="user_impatient_browser",
            rng_seed=5000 + i,
            traits={"pickiness": 0.50, "impatience": 0.95, "activity_rate": 0.40, "price_sensitivity": 0.80, "exploration_rate": 0.50},
        )
        pat = _make_actor(
            f"pat_{i:02d}",
            persona_id="user_power_user",
            rng_seed=6000 + i,
            traits={"pickiness": 0.40, "impatience": 0.10, "activity_rate": 0.90, "price_sensitivity": 0.20, "exploration_rate": 0.50},
        )
        if not engine.decide_continue_session(imp, steps_taken=1, last_latency_ms=1100.0).value:
            impatient_abandons += 1
        if not engine.decide_continue_session(pat, steps_taken=1, last_latency_ms=1100.0).value:
            patient_abandons += 1

    assert impatient_abandons > patient_abandons

    # Tight budget limits quantity on expensive Logeon/Dromikos items
    frugal = _make_actor(
        "frugal_01",
        persona_id="user_methodical_planner",
        rng_seed=7001,
        traits={"pickiness": 0.40, "impatience": 0.20, "activity_rate": 0.60, "price_sensitivity": 0.95, "exploration_rate": 0.30},
        preferences={"preferred_tags": ["concert"], "disliked_tags": [], "budget_ceiling": 550.0},
    )
    expensive_ticket = {"event_id": "evt_1", "name": "VIP Arena Show", "category": "concert", "ticket_price": 500.0}
    qty_dec = engine.choose_quantity(frugal, expensive_ticket, max_qty=4)
    assert qty_dec.value == 1


def test_repo_agnostic_catalog_extraction_across_sieve_logeon_and_dromikos() -> None:
    sieve_resp = {"items": [{"movie_id": 1, "title": "Matrix", "genres": "Action|Sci-Fi"}], "total": 1}
    logeon_resp = {"events": [{"event_id": "e1", "event_name": "Indie Night", "tags": [{"name": "Music"}], "ticket_price": 350}]}
    dromikos_resp = {"data": {"products": [{"product_id": "p9", "name": "Cold Brew", "category": "Beverages", "price": 120}]}}

    s_items = extract_catalog_items(sieve_resp)
    l_items = extract_catalog_items(logeon_resp)
    d_items = extract_catalog_items(dromikos_resp)

    assert len(s_items) == 1 and extract_item_id(s_items[0]) == 1
    assert extract_item_tags(s_items[0]) == ["action", "sci-fi"]

    assert len(l_items) == 1 and extract_item_id(l_items[0]) == "e1"
    assert extract_item_tags(l_items[0]) == ["music"]
    assert extract_item_price(l_items[0]) == 350.0

    assert len(d_items) == 1 and extract_item_id(d_items[0]) == "p9"
    assert extract_item_tags(d_items[0]) == ["beverages"]
    assert extract_item_price(d_items[0]) == 120.0