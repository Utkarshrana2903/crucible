from __future__ import annotations

from crucible.sim.population import _slugify_run_id


def test_slugify_run_id_separates_same_day_runs() -> None:
    s1 = _slugify_run_id("dryrun_20261228_221301")
    s2 = _slugify_run_id("dryrun_20261228_221500")
    assert s1 != s2
    assert s1 == _slugify_run_id("dryrun_20261228_221301")
    assert len(s1) <= 16
    assert len(s2) <= 16
    assert s1.replace("_", "").isalnum()
    assert s2.replace("_", "").isalnum()


def test_slugify_run_id_keeps_short_ids_readable() -> None:
    assert _slugify_run_id("sim_42") == "sim_42"
