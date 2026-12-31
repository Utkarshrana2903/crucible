from __future__ import annotations

import asyncio
import hashlib
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from crucible.compiler.journey_builder import synthesize_value_from_schema
from crucible.core.graph_schema import (
    AuthSchemeType,
    CanonicalAPIGraph,
    EndpointNode,
    HTTPMethod,
)
from crucible.engine.http_tools import CrucibleHTTPToolkit
from crucible.engine.memory import AgentMemory
from crucible.sim.schemas import (
    ActorRecord,
    ActorStatus,
    RoleCatalog,
    RoleDefinition,
    SimRunManifest,
    SimTargetGuardrail,
)

LOCALHOST_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})

TOKEN_RESPONSE_KEYS: tuple[str, ...] = (
    "access_token",
    "token",
    "jwt",
    "id_token",
)

USER_ID_RESPONSE_KEYS: tuple[str, ...] = (
    "user_id",
    "actor_id",
    "account_id",
    "id",
)

EXISTING_ACCOUNT_HINTS: tuple[str, ...] = (
    "already",
    "exists",
    "duplicate",
    "taken",
    "registered",
    "in use",
    "conflict",
)

FIRST_NAMES: tuple[str, ...] = (
    "Aarav",
    "Diya",
    "Kabir",
    "Meera",
    "Rohan",
    "Ananya",
    "Vikram",
    "Neha",
    "Arjun",
    "Priya",
    "Siddharth",
    "Kavya",
    "Nikhil",
    "Isha",
    "Dev",
    "Tara",
)

LAST_NAMES: tuple[str, ...] = (
    "Sharma",
    "Verma",
    "Patel",
    "Nair",
    "Mehta",
    "Kapoor",
    "Rao",
    "Singh",
    "Iyer",
    "Joshi",
    "Kulkarni",
    "Bose",
    "Gupta",
    "Malhotra",
    "Das",
    "Bhat",
)

PERSONA_ARCHETYPES: tuple[str, ...] = (
    "casual_explorer",
    "picky_critic",
    "power_user",
    "impatient_browser",
    "methodical_planner",
)


class SimGuardrailError(ValueError):
    """Raised when a simulation violates target-host or account-budget safety guardrails."""


@dataclass(slots=True)
class ActorCredentials:
    """In-memory credentials kept strictly inside CredentialVault (never written to traces/manifests)."""

    email: str
    username: str
    password: str
    display_name: str
    auth_token: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class CredentialVault:
    """In-memory credential store indexed by opaque `credentials_ref` strings."""

    def __init__(self) -> None:
        self._store: dict[str, ActorCredentials] = {}

    def store(self, ref: str, creds: ActorCredentials) -> None:
        self._store[ref] = creds

    def get(self, ref: str) -> ActorCredentials:
        if ref not in self._store:
            raise KeyError(f"Credentials not found in vault for ref '{ref}'")
        return self._store[ref]

    def set_token(self, ref: str, token: str) -> None:
        if ref in self._store:
            self._store[ref].auth_token = token

    def clear_token(self, ref: str) -> None:
        if ref in self._store:
            self._store[ref].auth_token = None

    def clear_all(self) -> None:
        self._store.clear()

    def __len__(self) -> int:
        return len(self._store)


@dataclass(slots=True)
class ActorSession:
    """Isolated runtime container binding one ActorRecord to its own AgentMemory."""

    record: ActorRecord
    memory: AgentMemory
    credentials_ref: str
    role_definition: RoleDefinition

    @property
    def actor_id(self) -> str:
        return self.record.actor_id

    @property
    def role(self) -> str:
        return self.record.role

    def mark_active(self) -> None:
        self.record.status = ActorStatus.ACTIVE

    def mark_completed(self) -> None:
        self.record.status = ActorStatus.COMPLETED
        self.record.session_state.update(
            {
                "total_requests": self.memory.total_requests,
                "error_4xx_count": self.memory.error_4xx_count,
                "error_5xx_count": self.memory.error_5xx_count,
                "network_error_count": self.memory.network_error_count,
            }
        )

    def _sync_request_counters(self) -> None:
        self.record.session_state.update(
            {
                "total_requests": self.memory.total_requests,
                "error_4xx_count": self.memory.error_4xx_count,
                "error_5xx_count": self.memory.error_5xx_count,
                "network_error_count": self.memory.network_error_count,
            }
        )

    def mark_failed(self, reason: str) -> None:
        self.record.status = ActorStatus.FAILED
        self._sync_request_counters()
        self.record.session_state["last_error"] = reason

    def mark_retired(self) -> None:
        self.record.status = ActorStatus.RETIRED
        self._sync_request_counters()
        self.record.session_state["session_invalidated"] = True


def validate_target_guardrail(
    target_base_url: str,
    role_counts: dict[str, int],
    guardrail: SimTargetGuardrail | None = None,
) -> None:
    """Enforce mandatory test-target host and bounded account-budget guardrails."""
    policy = guardrail or SimTargetGuardrail()
    parsed = urlsplit(target_base_url.strip())

    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise SimGuardrailError(
            f"Invalid target_base_url '{target_base_url}': must include http/https scheme and host."
        )

    host = parsed.hostname.lower()
    allowed = {h.lower() for h in policy.allowed_hosts}
    is_local = host in LOCALHOST_HOSTS

    if not is_local and host not in allowed and not policy.allow_non_localhost:
        raise SimGuardrailError(
            f"Refusing to populate non-local target '{host}'. "
            f"Pass an explicit test-target guardrail (`allow_non_localhost=True` or add '{host}' to `allowed_hosts`)."
        )

    if any(count < 0 for count in role_counts.values()):
        raise SimGuardrailError(f"Role counts must be non-negative, got: {role_counts}")

    total_accounts = sum(role_counts.values())
    if total_accounts <= 0:
        raise SimGuardrailError("At least 1 synthetic actor must be requested.")
    if total_accounts > policy.max_total_accounts:
        raise SimGuardrailError(
            f"Requested {total_accounts} synthetic accounts exceeds max_total_accounts="
            f"{policy.max_total_accounts}. Raise the explicit guardrail budget to proceed."
        )


def _deterministic_seed(*parts: Any) -> int:
    joined = "::".join(str(p) for p in parts).encode("utf-8")
    digest = hashlib.sha256(joined).digest()
    return int.from_bytes(digest[:4], "big")


def _slugify_run_id(run_id: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", run_id.lower()).strip("_") or "run"
    if len(cleaned) <= 16:
        return cleaned
    digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:8]
    prefix = cleaned[:7].rstrip("_") or "run"
    return f"{prefix}_{digest}"



def _extract_token_from_body(body: Any) -> str | None:
    if not isinstance(body, dict):
        return None
    for key in TOKEN_RESPONSE_KEYS:
        val = body.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for wrapper in ("data", "user", "auth", "authentication", "result", "account", "session"):
        nested = body.get(wrapper)
        if isinstance(nested, dict):
            for key in TOKEN_RESPONSE_KEYS:
                val = nested.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    return None


def _extract_jwt_sub(token: str | None) -> str | None:
    """Decode JWT payload `sub` claim without verification for local run identity reconciliation."""
    if not token or not isinstance(token, str) or token.count(".") < 2:
        return None
    try:
        import base64
        import json as _json

        payload_b64 = token.split(".")[1]
        payload_b64 += "=" * (-len(payload_b64) % 4)
        data = _json.loads(base64.urlsafe_b64decode(payload_b64.encode("ascii")).decode("utf-8"))
        sub = data.get("sub") or data.get("user_id") or data.get("id")
        return str(sub) if sub is not None else None
    except Exception:
        return None


def _extract_user_id_from_body(body: Any) -> Any:
    if not isinstance(body, dict):
        return None
    for key in USER_ID_RESPONSE_KEYS:
        if body.get(key) is not None:
            return body[key]
    for container_key in ("user", "account", "data"):
        nested = body.get(container_key)
        if isinstance(nested, dict):
            for key in USER_ID_RESPONSE_KEYS:
                if nested.get(key) is not None:
                    return nested[key]
    return None


def _looks_like_existing_account(status_code: int | None, body: Any) -> bool:
    if status_code == 409:
        return True
    if status_code in {400, 422}:
        text = str(body or "").lower()
        return any(hint in text for hint in EXISTING_ACCOUNT_HINTS)
    return False


def _build_register_payload(
    ep: EndpointNode,
    creds: ActorCredentials,
    role_def: RoleDefinition,
) -> dict[str, Any]:
    schema = ep.request_body_schema if isinstance(ep.request_body_schema, dict) else {}
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}

    # Unwrap single nested object envelope (e.g. RealWorld {"user": {"email": ..., "password": ...}})
    envelope_key: str | None = None
    target_props = props
    target_schema = schema
    if len(props) == 1:
        sole_key, sole_spec = next(iter(props.items()))
        if isinstance(sole_spec, dict) and (
            sole_spec.get("type") == "object" or isinstance(sole_spec.get("properties"), dict)
        ):
            envelope_key = sole_key
            target_schema = sole_spec
            target_props = sole_spec.get("properties") if isinstance(sole_spec.get("properties"), dict) else {}

    if target_props:
        synthesized = synthesize_value_from_schema(target_schema)
        body: dict[str, Any] = dict(synthesized) if isinstance(synthesized, dict) else {}
        for field_name in list(target_props.keys()):
            low = field_name.lower()
            if "email" in low:
                body[field_name] = creds.email
            elif "password" in low or "passwd" in low:
                body[field_name] = creds.password
            elif low in {"username", "user_name", "handle"}:
                body[field_name] = creds.username
            elif low in {"name", "full_name", "fullname", "display_name"}:
                body[field_name] = creds.display_name
    else:
        body = {
            "email": creds.email,
            "password": creds.password,
            "username": creds.username,
            "name": creds.display_name,
        }

    # Apply role-specific overrides (e.g., {"role": "merchant"} -> schema enum casing "CUSTOMER")
    if role_def.registration_payload_overrides:
        for ov_key, ov_val in role_def.registration_payload_overrides.items():
            matched_val = ov_val
            p_spec = props.get(ov_key) if isinstance(props, dict) else None
            if isinstance(p_spec, dict) and isinstance(p_spec.get("enum"), list) and isinstance(ov_val, str):
                for ev in p_spec["enum"]:
                    if isinstance(ev, str) and ev.lower() == ov_val.lower():
                        matched_val = ev
                        break
            body[ov_key] = matched_val

    return {envelope_key: body} if envelope_key else body


def _build_login_payload(
    ep: EndpointNode,
    creds: ActorCredentials,
) -> dict[str, Any]:
    schema = ep.request_body_schema if isinstance(ep.request_body_schema, dict) else {}
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}

    envelope_key: str | None = None
    target_props = props
    if len(props) == 1:
        sole_key, sole_spec = next(iter(props.items()))
        if isinstance(sole_spec, dict) and (
            sole_spec.get("type") == "object" or isinstance(sole_spec.get("properties"), dict)
        ):
            envelope_key = sole_key
            target_props = sole_spec.get("properties") if isinstance(sole_spec.get("properties"), dict) else {}

    if target_props:
        body: dict[str, Any] = {}
        for field_name in target_props.keys():
            low = field_name.lower()
            if "email" in low:
                body[field_name] = creds.email
            elif "password" in low or "passwd" in low:
                body[field_name] = creds.password
            elif low in {"username", "user_name", "identifier", "login"}:
                body[field_name] = creds.email if "email" not in target_props else creds.username
        if body:
            return {envelope_key: body} if envelope_key else body

    return {"email": creds.email, "password": creds.password}


class PopulationFactory:
    """Manages the full synthetic actor lifecycle: Generate -> Register -> Authenticate -> Activate -> Complete -> Retire."""

    def __init__(
        self,
        *,
        run_id: str,
        graph: CanonicalAPIGraph,
        role_catalog: RoleCatalog,
        toolkit: CrucibleHTTPToolkit,
        guardrail: SimTargetGuardrail | None = None,
        seed: int = 42,
        vault: CredentialVault | None = None,
    ) -> None:
        self.run_id = run_id
        self.graph = graph
        self.role_catalog = role_catalog
        self.toolkit = toolkit
        self.guardrail = guardrail or SimTargetGuardrail()
        self.seed = seed
        self.vault = vault or CredentialVault()
        self._run_slug = _slugify_run_id(run_id)

    def generate_actors(self, role_counts: dict[str, int]) -> list[ActorSession]:
        """Step 1 (Generate): Create deterministic, isolated synthetic actors and store secrets in CredentialVault."""
        validate_target_guardrail(
            self.toolkit.base_url,
            role_counts,
            guardrail=self.guardrail,
        )

        sessions: list[ActorSession] = []
        for role_name, count in role_counts.items():
            if count == 0:
                continue
            role_def = self.role_catalog.get_role(role_name)
            if role_def is None:
                available = sorted(self.role_catalog.roles.keys())
                raise ValueError(
                    f"Unknown simulation role '{role_name}'. Available roles in roles.yaml: {available}"
                )

            for idx in range(1, count + 1):
                actor_id = f"{role_name}_{idx:04d}"
                actor_seed = _deterministic_seed(self.seed, self.run_id, role_name, idx)
                rng = random.Random(actor_seed)

                seeded_pool = role_def.seeded_accounts or []
                is_seeded = len(seeded_pool) > 0
                seeded_meta: dict[str, Any] = {}
                if is_seeded:
                    acct = seeded_pool[(idx - 1) % len(seeded_pool)]
                    email = str(acct["email"]).strip()
                    password = str(acct["password"])
                    username = str(acct.get("username") or email.split("@")[0])
                    display_name = str(acct.get("display_name") or f"{role_name.title()} {idx}")
                    seeded_meta = {
                        k: v for k, v in acct.items()
                        if k not in {"email", "password", "username", "display_name"} and v is not None
                    }
                else:
                    first = rng.choice(FIRST_NAMES)
                    last = rng.choice(LAST_NAMES)
                    display_name = f"{first} {last}"
                    username = f"crucible_{self._run_slug}_{role_name}_{idx:04d}"
                    email = f"{username}@example.com"
                    pw_hex = hashlib.sha256(
                        f"pw::{self.seed}::{self.run_id}::{actor_id}".encode("utf-8")
                    ).hexdigest()[:10]
                    password = f"Cr!{pw_hex}9a"

                credentials_ref = f"vault://{self.run_id}/{actor_id}"
                self.vault.store(
                    credentials_ref,
                    ActorCredentials(
                        email=email,
                        username=username,
                        password=password,
                        display_name=display_name,
                    ),
                )

                persona_id = f"{role_name}_{rng.choice(PERSONA_ARCHETYPES)}"
                traits = {
                    "pickiness": round(rng.uniform(0.15, 0.95), 3),
                    "impatience": round(rng.uniform(0.10, 0.90), 3),
                    "activity_rate": round(rng.uniform(0.25, 1.00), 3),
                    "price_sensitivity": round(rng.uniform(0.10, 0.95), 3),
                    "exploration_rate": round(rng.uniform(0.10, 0.90), 3),
                }

                record = ActorRecord(
                    actor_id=actor_id,
                    role=role_name,
                    persona_id=persona_id,
                    credentials_ref=credentials_ref,
                    session_state={
                        "email": email,
                        "username": username,
                        "display_name": display_name,
                        "resumed_existing_account": False,
                        "seeded_account": is_seeded,
                    },
                    traits=traits,
                    preferences={},
                    rng_seed=actor_seed,
                    status=ActorStatus.GENERATED,
                )
                memory = AgentMemory(agent_id=actor_id)
                for mk, mv in seeded_meta.items():
                    memory.set_var(mk, mv)
                    record.session_state[mk] = mv
                sessions.append(
                    ActorSession(
                        record=record,
                        memory=memory,
                        credentials_ref=credentials_ref,
                        role_definition=role_def,
                    )
                )

        return sessions

    async def register_actor(self, session: ActorSession) -> bool:
        """Step 2 (Register): Provision actor via target app API with idempotent resume on 409."""
        if session.record.session_state.get("seeded_account"):
            session.record.status = ActorStatus.REGISTERED
            session.record.session_state["registration_skipped"] = "seeded_account"
            return True
        if (session.role_definition.static_token or "").strip():
            session.record.status = ActorStatus.REGISTERED
            session.record.session_state["registration_skipped"] = "static_token"
            return True
        reg_ep_id = session.role_definition.register_endpoint_id
        if not reg_ep_id:
            session.record.status = ActorStatus.REGISTERED
            session.record.session_state["registration_skipped"] = "no_register_endpoint"
            return True

        ep = self.graph.get_endpoint(reg_ep_id)
        if ep is None:
            session.mark_failed(f"Register endpoint '{reg_ep_id}' not found in api_graph.json")
            return False

        creds = self.vault.get(session.credentials_ref)
        payload = _build_register_payload(ep, creds, session.role_definition)

        reg_ct = (
            str(ep.request_body_schema.get("x-content-type"))
            if isinstance(ep.request_body_schema, dict) and ep.request_body_schema.get("x-content-type")
            else "application/json"
        )
        event = await self.toolkit.execute_request(
            method=ep.method,
            path=ep.path,
            memory=session.memory,
            endpoint_id=ep.id,
            auth_scheme=AuthSchemeType.NONE,
            headers={"Content-Type": reg_ct},
            body=payload,
            is_auth_step=True,
            skip_auto_auth=True,
            agent_thought=f"[sim:register] provisioning {session.actor_id} ({session.role})",
        )

        if (
            (event.status_code is None or not (200 <= event.status_code < 300))
            and not _looks_like_existing_account(event.status_code, event.response_body)
            and reg_ct == "application/json"
            and isinstance(payload, dict)
            and "user" not in payload
        ):
            event = await self.toolkit.execute_request(
                method=ep.method,
                path=ep.path,
                memory=session.memory,
                endpoint_id=ep.id,
                auth_scheme=AuthSchemeType.NONE,
                headers={"Content-Type": reg_ct},
                body={"user": payload},
                is_auth_step=True,
                skip_auto_auth=True,
                agent_thought=f"[sim:register] retrying nested user envelope for {session.actor_id}",
            )

        if event.status_code is not None and 200 <= event.status_code < 300:
            session.record.status = ActorStatus.REGISTERED
            token = _extract_token_from_body(event.response_body)
            if token:
                session.memory.set_var("auth_token", token)
                self.vault.set_token(session.credentials_ref, token)
            user_id = _extract_user_id_from_body(event.response_body) or (
                _extract_jwt_sub(str(token)) if token else None
            )
            if user_id is not None:
                session.record.session_state["user_id"] = user_id
                session.memory.set_var("user_id", user_id)
            return True

        if _looks_like_existing_account(event.status_code, event.response_body):
            # Idempotent resume: account already provisioned by an earlier run with this run_id
            session.record.status = ActorStatus.REGISTERED
            session.record.session_state["resumed_existing_account"] = True
            return True

        session.mark_failed(
            f"Registration failed with status={event.status_code}, error={event.error}"
        )
        return False

    async def authenticate_actor(
        self,
        session: ActorSession,
        *,
        always_login: bool = True,
        verify_profile: bool = False,
    ) -> bool:
        """Step 3 (Authenticate): Obtain an isolated actor-specific session token or cookie."""
        if session.record.status == ActorStatus.FAILED:
            return False

        static_tok = (session.role_definition.static_token or "").strip()
        if static_tok:
            static_hdr = (session.role_definition.static_header or "Authorization").strip() or "Authorization"
            val = static_tok
            if static_hdr.lower() == "authorization" and not val.lower().startswith(("bearer ", "basic ", "token ")):
                val = f"Bearer {val}"
            session.memory.set_var("auth_token", static_tok)
            session.memory.set_var("static_auth_header", static_hdr)
            session.memory.set_var("static_auth_token_value", val)
            session.record.status = ActorStatus.AUTHENTICATED
            session.record.session_state["authenticated"] = True
            session.record.session_state["auth_mode"] = "static_token"
            return True

        login_ep_id = session.role_definition.login_endpoint_id
        if not login_ep_id:
            session.record.status = ActorStatus.AUTHENTICATED
            session.record.session_state["auth_skipped"] = "no_login_endpoint"
            return True

        # Allow reusing a registration-minted token when caller opts out of forcing a separate login
        if not always_login and (session.memory.has_var("auth_token") or session.memory.cookies):
            session.record.status = ActorStatus.AUTHENTICATED
            session.record.session_state["authenticated"] = True
            session.record.session_state["reused_register_token"] = True
            if verify_profile:
                await self.verify_actor_profile(session)
            return True

        ep = self.graph.get_endpoint(login_ep_id)
        if ep is None:
            session.mark_failed(f"Login endpoint '{login_ep_id}' not found in api_graph.json")
            return False

        creds = self.vault.get(session.credentials_ref)
        payload = _build_login_payload(ep, creds)

        login_ct = (
            str(ep.request_body_schema.get("x-content-type"))
            if isinstance(ep.request_body_schema, dict) and ep.request_body_schema.get("x-content-type")
            else "application/json"
        )
        event = await self.toolkit.execute_request(
            method=ep.method,
            path=ep.path,
            memory=session.memory,
            endpoint_id=ep.id,
            auth_scheme=AuthSchemeType.NONE,
            headers={"Content-Type": login_ct},
            body=payload,
            is_auth_step=True,
            skip_auto_auth=True,
            agent_thought=f"[sim:auth] authenticating {session.actor_id} ({session.role})",
        )

        if (
            (event.status_code is None or not (200 <= event.status_code < 300))
            and login_ct == "application/json"
            and isinstance(payload, dict)
            and "user" not in payload
        ):
            event = await self.toolkit.execute_request(
                method=ep.method,
                path=ep.path,
                memory=session.memory,
                endpoint_id=ep.id,
                auth_scheme=AuthSchemeType.NONE,
                headers={"Content-Type": login_ct},
                body={"user": payload},
                is_auth_step=True,
                skip_auto_auth=True,
                agent_thought=f"[sim:auth] retrying nested user envelope for {session.actor_id}",
            )

        if event.status_code is None or not (200 <= event.status_code < 300):
            session.mark_failed(
                f"Authentication failed with status={event.status_code}, error={event.error}"
            )
            return False

        token = _extract_token_from_body(event.response_body) or session.memory.get_var("auth_token")
        if token:
            session.memory.set_var("auth_token", str(token))
            self.vault.set_token(session.credentials_ref, str(token))

        has_session = bool(token) or bool(session.memory.cookies)
        if not has_session:
            session.mark_failed("Login returned 2xx but neither auth token nor session cookie was found.")
            return False

        user_id = _extract_user_id_from_body(event.response_body)
        if user_id is not None:
            session.record.session_state["user_id"] = user_id
            session.memory.set_var("user_id", user_id)

        session.record.status = ActorStatus.AUTHENTICATED
        session.record.session_state["authenticated"] = True

        if verify_profile and session.role_definition.profile_endpoint_id:
            await self.verify_actor_profile(session)

        return True

    async def reauthenticate_actor(self, session: ActorSession) -> bool:
        """Refresh an expired session token/cookie mid-workflow without mutating actor status."""
        login_ep_id = session.role_definition.login_endpoint_id
        if not login_ep_id:
            return False
        ep = self.graph.get_endpoint(login_ep_id)
        if ep is None:
            return False
        try:
            creds = self.vault.get(session.credentials_ref)
        except KeyError:
            return False

        payload = _build_login_payload(ep, creds)
        login_ct = (
            str(ep.request_body_schema.get("x-content-type"))
            if isinstance(ep.request_body_schema, dict) and ep.request_body_schema.get("x-content-type")
            else "application/json"
        )
        event = await self.toolkit.execute_request(
            method=ep.method,
            path=ep.path,
            memory=session.memory,
            endpoint_id=ep.id,
            auth_scheme=AuthSchemeType.NONE,
            headers={"Content-Type": login_ct},
            body=payload,
            is_auth_step=True,
            skip_auto_auth=True,
            agent_thought=f"[sim:reauth] refreshing expired session for {session.actor_id} ({session.role})",
        )
        if event.status_code is None or not (200 <= event.status_code < 300):
            return False

        token = _extract_token_from_body(event.response_body) or session.memory.get_var("auth_token")
        if token:
            session.memory.set_var("auth_token", str(token))
            self.vault.set_token(session.credentials_ref, str(token))

        if not (bool(token) or bool(session.memory.cookies)):
            return False

        session.record.session_state["reauth_count"] = int(
            session.record.session_state.get("reauth_count", 0)
        ) + 1
        return True

    async def verify_actor_profile(self, session: ActorSession) -> dict[str, Any] | None:
        """Call the role's profile endpoint (e.g. GET /auth/me) to confirm session isolation."""
        prof_ep_id = session.role_definition.profile_endpoint_id
        if not prof_ep_id:
            return None
        ep = self.graph.get_endpoint(prof_ep_id)
        if ep is None:
            return None

        event = await self.toolkit.execute_request(
            method=ep.method,
            path=ep.path,
            memory=session.memory,
            endpoint_id=ep.id,
            auth_scheme=ep.auth.scheme,
            agent_thought=f"[sim:profile] verifying session for {session.actor_id}",
        )
        if event.status_code is not None and 200 <= event.status_code < 300 and isinstance(event.response_body, dict):
            user_id = _extract_user_id_from_body(event.response_body)
            if user_id is not None:
                session.record.session_state["user_id"] = user_id
                session.memory.set_var("user_id", user_id)
            if event.response_body.get("email"):
                session.record.session_state["verified_email"] = event.response_body["email"]
            return event.response_body
        return None

    async def provision_population(
        self,
        role_counts: dict[str, int],
        *,
        concurrency: int = 10,
        verify_profile: bool = False,
        always_login: bool = False,
        manifest_path: Path | None = None,
    ) -> list[ActorSession]:
        """Generate, register, and authenticate a bounded multi-role population with isolated sessions."""
        sessions = self.generate_actors(role_counts)
        sem = asyncio.Semaphore(max(1, concurrency))

        async def _provision_one(session: ActorSession) -> None:
            async with sem:
                registered = await self.register_actor(session)
                if registered:
                    await self.authenticate_actor(
                        session,
                        always_login=always_login,
                        verify_profile=verify_profile,
                    )

        await asyncio.gather(*(_provision_one(s) for s in sessions))

        if manifest_path is not None:
            self.write_manifest(sessions, role_counts=role_counts, concurrency=concurrency, path=manifest_path)

        return sessions

    async def retire_population(
        self,
        sessions: list[ActorSession],
        *,
        cleanup_via_api: bool = True,
        concurrency: int = 10,
        manifest_path: Path | None = None,
    ) -> dict[str, Any]:
        """Step 6 (Retire): Invoke supported API DELETE cleanup endpoints, invalidate sessions, and account for data."""
        sem = asyncio.Semaphore(max(1, concurrency))
        api_deletions_attempted = 0
        api_deletions_succeeded = 0
        unsupported_roles: set[str] = set()

        async def _retire_one(session: ActorSession) -> None:
            nonlocal api_deletions_attempted, api_deletions_succeeded
            async with sem:
                if cleanup_via_api and session.record.status not in {ActorStatus.FAILED, ActorStatus.GENERATED}:
                    # 1. Clean up any tracked created resources exposing a delete path
                    for res in reversed(session.record.created_resources):
                        del_path = res.get("delete_path")
                        if isinstance(del_path, str) and del_path:
                            api_deletions_attempted += 1
                            ev = await self.toolkit.execute_request(
                                method=HTTPMethod.DELETE,
                                path=del_path,
                                memory=session.memory,
                                endpoint_id=res.get("delete_endpoint_id"),
                                auth_scheme=AuthSchemeType.BEARER_JWT,
                                agent_thought=f"[sim:cleanup] deleting resource {del_path} for {session.actor_id}",
                            )
                            if ev.status_code is not None and (200 <= ev.status_code < 300 or ev.status_code == 404):
                                api_deletions_succeeded += 1

                    # 2. Invoke supported account-delete API endpoint if present in api_graph.json
                    del_ep_id = session.role_definition.delete_account_endpoint_id
                    if del_ep_id:
                        ep = self.graph.get_endpoint(del_ep_id)
                        if ep is not None:
                            api_deletions_attempted += 1
                            ev = await self.toolkit.execute_request(
                                method=ep.method,
                                path=ep.path,
                                memory=session.memory,
                                endpoint_id=ep.id,
                                auth_scheme=ep.auth.scheme,
                                agent_thought=f"[sim:cleanup] deleting synthetic account {session.actor_id}",
                            )
                            if ev.status_code is not None and (200 <= ev.status_code < 300 or ev.status_code == 404):
                                api_deletions_succeeded += 1
                                session.record.session_state["account_deleted_via_api"] = True
                    else:
                        unsupported_roles.add(session.role)

                # Invalidate in-memory session credentials regardless of API cleanup support
                session.memory.variables.pop("auth_token", None)
                session.memory.cookies.clear()
                self.vault.clear_token(session.credentials_ref)
                if session.record.status != ActorStatus.FAILED:
                    session.mark_retired()

        await asyncio.gather(*(_retire_one(s) for s in sessions))

        cleanup_summary: dict[str, Any] = {
            "actors_total": len(sessions),
            "actors_retired": sum(1 for s in sessions if s.record.status == ActorStatus.RETIRED),
            "actors_failed": sum(1 for s in sessions if s.record.status == ActorStatus.FAILED),
            "api_deletions_attempted": api_deletions_attempted,
            "api_deletions_succeeded": api_deletions_succeeded,
            "unsupported_account_delete_roles": sorted(unsupported_roles),
            "accounted_actor_ids": [s.actor_id for s in sessions],
        }

        if manifest_path is not None:
            role_counts: dict[str, int] = {}
            for s in sessions:
                role_counts[s.role] = role_counts.get(s.role, 0) + 1
            self.write_manifest(
                sessions,
                role_counts=role_counts,
                concurrency=concurrency,
                path=manifest_path,
                cleanup_summary=cleanup_summary,
            )

        return cleanup_summary

    def write_manifest(
        self,
        sessions: list[ActorSession],
        *,
        role_counts: dict[str, int],
        concurrency: int,
        path: Path,
        cleanup_summary: dict[str, Any] | None = None,
    ) -> SimRunManifest:
        """Persist a credential-free population manifest for resume & cleanup accounting."""
        manifest = SimRunManifest(
            run_id=self.run_id,
            repo_name=self.graph.metadata.repo_name,
            target_base_url=self.toolkit.base_url,
            seed=self.seed,
            role_counts=role_counts,
            concurrency=concurrency,
            actors=[s.record for s in sessions],
            cleanup_summary=cleanup_summary or {},
        )
        manifest.save_json(path)
        return manifest