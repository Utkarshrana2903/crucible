import json
from pathlib import Path
from typing import Any

import httpx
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
from crucible.core.trace_schema import read_trace_events
from crucible.engine.http_tools import AsyncTraceWriter, CrucibleHTTPToolkit
from crucible.sim.population import (
    PopulationFactory,
    SimGuardrailError,
    validate_target_guardrail,
)
from crucible.sim.roles import infer_role_catalog
from crucible.sim.schemas import ActorStatus, SimRunManifest, SimTargetGuardrail
from crucible.verifier.universal_checks import run_universal_checks


def _build_multi_role_graph() -> CanonicalAPIGraph:
    prov = SourceProvenance(layer=DiscoveryLayer.OPENAPI, file_path="openapi.json")
    return CanonicalAPIGraph(
        metadata=RepoMetadata(
            repo_name="dromikos",
            repo_path="/tmp/dromikos",
            target_base_url="http://localhost:8000",
        ),
        endpoints=[
            EndpointNode(
                id="POST:/api/v1/auth/register",
                method=HTTPMethod.POST,
                path="/api/v1/auth/register",
                request_body_schema={
                    "type": "object",
                    "required": ["email", "password", "role"],
                    "properties": {
                        "email": {"type": "string", "format": "email"},
                        "password": {"type": "string"},
                        "name": {"type": "string"},
                        "role": {"type": "string", "enum": ["user", "merchant"]},
                    },
                },
                chaos=ChaosMetadata(is_write=True),
                provenance=prov,
            ),
            EndpointNode(
                id="POST:/api/v1/auth/login",
                method=HTTPMethod.POST,
                path="/api/v1/auth/login",
                request_body_schema={
                    "type": "object",
                    "required": ["email", "password"],
                    "properties": {
                        "email": {"type": "string"},
                        "password": {"type": "string"},
                    },
                },
                chaos=ChaosMetadata(is_write=True),
                provenance=prov,
            ),
            EndpointNode(
                id="GET:/api/v1/auth/me",
                method=HTTPMethod.GET,
                path="/api/v1/auth/me",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                provenance=prov,
            ),
            EndpointNode(
                id="DELETE:/api/v1/auth/me",
                method=HTTPMethod.DELETE,
                path="/api/v1/auth/me",
                auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT, header_or_cookie_name="Authorization"),
                chaos=ChaosMetadata(is_write=True),
                provenance=prov,
            ),
            EndpointNode(
                id="POST:/api/v1/merchant/stores",
                method=HTTPMethod.POST,
                path="/api/v1/merchant/stores",
                auth=AuthRequirement(
                    scheme=AuthSchemeType.BEARER_JWT,
                    header_or_cookie_name="Authorization",
                    required_roles=["merchant"],
                ),
                chaos=ChaosMetadata(is_write=True),
                provenance=prov,
            ),
        ],
    )


def _make_mock_app() -> tuple[httpx.MockTransport, dict[str, dict[str, Any]]]:
    """Stateful in-memory multi-role auth server for testing provisioning, isolation, resume, and cleanup."""
    users_by_email: dict[str, dict[str, Any]] = {}
    tokens_to_email: dict[str, str] = {}
    next_id = {"val": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method.upper()

        if method == "POST" and path == "/api/v1/auth/register":
            body = json.loads(request.content.decode("utf-8"))
            email = body["email"]
            if email in users_by_email:
                return httpx.Response(409, json={"detail": "User with this email already exists"})
            uid = next_id["val"]
            next_id["val"] += 1
            users_by_email[email] = {
                "user_id": uid,
                "email": email,
                "password": body["password"],
                "role": body.get("role", "user"),
                "name": body.get("name", ""),
            }
            return httpx.Response(201, json={"user_id": uid, "email": email, "role": body.get("role", "user")})

        if method == "POST" and path == "/api/v1/auth/login":
            body = json.loads(request.content.decode("utf-8"))
            email = body.get("email")
            user = users_by_email.get(email)
            if not user or user["password"] != body.get("password"):
                return httpx.Response(401, json={"detail": "Invalid credentials"})
            token = f"jwt_secret_tok_{user['user_id']}_{user['role']}"
            tokens_to_email[token] = email
            return httpx.Response(200, json={"access_token": token, "user_id": user["user_id"]})

        auth_header = request.headers.get("authorization", "")
        if not auth_header.startswith("Bearer "):
            return httpx.Response(401, json={"detail": "Missing token"})
        token = auth_header.removeprefix("Bearer ").strip()
        email = tokens_to_email.get(token)
        if not email or email not in users_by_email:
            return httpx.Response(401, json={"detail": "Invalid token"})
        user = users_by_email[email]

        if method == "GET" and path == "/api/v1/auth/me":
            return httpx.Response(
                200,
                json={"user_id": user["user_id"], "email": user["email"], "role": user["role"]},
            )

        if method == "DELETE" and path == "/api/v1/auth/me":
            users_by_email.pop(email, None)
            tokens_to_email.pop(token, None)
            return httpx.Response(200, json={"deleted": True})

        return httpx.Response(404, json={"detail": "Not found"})

    return httpx.MockTransport(handler), users_by_email


def test_target_guardrail_blocks_production_hosts_and_account_budget_overflow() -> None:
    # Default allows localhost within budget
    validate_target_guardrail("http://localhost:8000", {"user": 10})
    validate_target_guardrail("http://127.0.0.1:8000", {"user": 10, "merchant": 2})

    # Non-localhost blocked unless explicitly permitted
    with pytest.raises(SimGuardrailError, match="non-local target"):
        validate_target_guardrail("https://api.prod-app.com", {"user": 5})

    # Explicitly permitted staging host passes
    validate_target_guardrail(
        "https://staging.example.com",
        {"user": 5},
        guardrail=SimTargetGuardrail(allowed_hosts=["staging.example.com"], max_total_accounts=50),
    )

    # Account budget overflow blocked
    with pytest.raises(SimGuardrailError, match="max_total_accounts"):
        validate_target_guardrail(
            "http://localhost:8000",
            {"user": 80, "merchant": 25},
            guardrail=SimTargetGuardrail(max_total_accounts=100),
        )


@pytest.mark.asyncio
async def test_population_factory_full_lifecycle_isolation_redaction_and_cleanup(tmp_path: Path) -> None:
    graph = _build_multi_role_graph()
    catalog = infer_role_catalog(graph)
    transport, server_users = _make_mock_app()

    traces_path = tmp_path / "traces.jsonl"
    manifest_path = tmp_path / "population_manifest.json"
    writer = AsyncTraceWriter(traces_path, redact_credentials=True)

    async with httpx.AsyncClient(transport=transport) as client:
        toolkit = CrucibleHTTPToolkit(
            run_id="sim_run_01",
            base_url="http://localhost:8000",
            client=client,
            trace_writer=writer,
        )
        factory = PopulationFactory(
            run_id="sim_run_01",
            graph=graph,
            role_catalog=catalog,
            toolkit=toolkit,
            seed=42,
        )

        # Provision 10 independent actors across 2 roles (7 users + 3 merchants)
        sessions = await factory.provision_population(
            {"user": 7, "merchant": 3},
            concurrency=4,
            verify_profile=True,
            manifest_path=manifest_path,
        )

        assert len(sessions) == 10
        assert len(server_users) == 10

        seen_emails: set[str] = set()
        seen_tokens: set[str] = set()
        raw_secrets: list[str] = []

        for s in sessions:
            assert s.record.status == ActorStatus.AUTHENTICATED
            creds = factory.vault.get(s.credentials_ref)
            tok = s.memory.get_var("auth_token")
            assert tok is not None
            seen_emails.add(creds.email)
            seen_tokens.add(tok)
            raw_secrets.extend([creds.password, tok])

            # Confirm isolated session: /auth/me matched each actor's exact own email
            assert s.record.session_state["verified_email"] == creds.email
            assert server_users[creds.email]["role"] == s.role

            # Exercise Activate -> Complete lifecycle transitions
            s.mark_active()
            assert s.record.status == ActorStatus.ACTIVE
            s.mark_completed()
            assert s.record.status == ActorStatus.COMPLETED

        assert len(seen_emails) == 10
        assert len(seen_tokens) == 10

        # Retire & clean up via supported API DELETE /api/v1/auth/me
        cleanup = await factory.retire_population(
            sessions,
            cleanup_via_api=True,
            manifest_path=manifest_path,
        )
        assert cleanup["actors_retired"] == 10
        assert cleanup["api_deletions_attempted"] == 10
        assert cleanup["api_deletions_succeeded"] == 10
        assert len(server_users) == 0
        assert all(s.record.status == ActorStatus.RETIRED for s in sessions)
        assert all(s.memory.get_var("auth_token") is None for s in sessions)

    # Zero credentials leaked into traces.jsonl or population_manifest.json
    traces_raw = traces_path.read_text(encoding="utf-8")
    manifest_raw = manifest_path.read_text(encoding="utf-8")
    for secret in raw_secrets:
        assert secret not in traces_raw
        assert secret not in manifest_raw
    assert "[REDACTED]" in traces_raw

    # Manifest reloads cleanly with all 10 actors accounted for
    loaded_manifest = SimRunManifest.load_json(manifest_path)
    assert len(loaded_manifest.actors) == 10
    assert loaded_manifest.cleanup_summary["actors_retired"] == 10

    # Stage 4 universal checks consume redacted simulation traces with zero false positives
    events = read_trace_events(traces_path)
    findings, _checks = run_universal_checks(events, graph)
    assert findings == []


@pytest.mark.asyncio
async def test_population_factory_idempotent_resume_reuses_existing_run_accounts(tmp_path: Path) -> None:
    graph = _build_multi_role_graph()
    catalog = infer_role_catalog(graph)
    transport, server_users = _make_mock_app()

    async with httpx.AsyncClient(transport=transport) as client:
        toolkit = CrucibleHTTPToolkit(
            run_id="sim_resume_01",
            base_url="http://localhost:8000",
            client=client,
            trace_writer=AsyncTraceWriter(tmp_path / "traces.jsonl", redact_credentials=True),
        )

        # First run creates 5 accounts
        factory_1 = PopulationFactory(
            run_id="sim_resume_01",
            graph=graph,
            role_catalog=catalog,
            toolkit=toolkit,
            seed=99,
        )
        first_sessions = await factory_1.provision_population({"user": 5}, concurrency=3)
        assert len(server_users) == 5
        assert all(s.record.status == ActorStatus.AUTHENTICATED for s in first_sessions)
        assert all(s.record.session_state["resumed_existing_account"] is False for s in first_sessions)

        # Second run with the same run_id & seed resumes cleanly without creating duplicates
        factory_2 = PopulationFactory(
            run_id="sim_resume_01",
            graph=graph,
            role_catalog=catalog,
            toolkit=toolkit,
            seed=99,
        )
        resumed_sessions = await factory_2.provision_population(
            {"user": 5},
            concurrency=3,
            verify_profile=True,
        )
        assert len(server_users) == 5  # Zero duplicate accounts
        assert all(s.record.status == ActorStatus.AUTHENTICATED for s in resumed_sessions)
        assert all(s.record.session_state["resumed_existing_account"] is True for s in resumed_sessions)
        assert [s.record.session_state["email"] for s in resumed_sessions] == [
            s.record.session_state["email"] for s in first_sessions
        ]