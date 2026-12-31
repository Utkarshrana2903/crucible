from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from crucible.core.graph_schema import (
    AuthRequirement,
    AuthSchemeType,
    CanonicalAPIGraph,
    EndpointNode,
    DiscoveryLayer,
    HTTPMethod,
    RepoMetadata,
    SourceProvenance,
)
from crucible.discovery.ast_extractor import extract_api_from_ast
from crucible.engine.http_tools import AsyncTraceWriter, CrucibleHTTPToolkit
from crucible.engine.memory import AgentMemory
from crucible.sim.roles import ActionMapping, RoleCatalog, RoleDefinition
from crucible.sim.workflows import synthesize_default_workflows


def test_go_gin_multigroup_prefix_and_test_file_exclusion(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example.com/realworld\n\ngo 1.21\n", encoding="utf-8")
    (tmp_path / "hello.go").write_text(
        """package main

import (
    "github.com/gin-gonic/gin"
    "example.com/realworld/users"
    "example.com/realworld/articles"
)

func main() {
    r := gin.Default()
    v1 := r.Group("/api")
    users.UsersRegister(v1.Group("/users"))
    users.UserRegister(v1.Group("/user"))
    users.ProfileRegister(v1.Group("/profiles"))
    articles.ArticlesRegister(v1.Group("/articles"))
    articles.TagsRegister(v1.Group("/tags"))
    r.Run()
}
""",
        encoding="utf-8",
    )
    (tmp_path / "hello_test.go").write_text(
        """package main

import "github.com/gin-gonic/gin"

func TestRoutes() {
    r := gin.Default()
    r.GET("/test", func(c *gin.Context) {})
}
""",
        encoding="utf-8",
    )
    (tmp_path / "users").mkdir()
    (tmp_path / "users" / "routers.go").write_text(
        """package users

import "github.com/gin-gonic/gin"

func UsersRegister(router *gin.RouterGroup) {
    router.POST("/", UsersRegistration)
    router.POST("/login", UsersLogin)
}

func UserRegister(router *gin.RouterGroup) {
    router.GET("/", UserRetrieve)
    router.PUT("/", UserUpdate)
}

func ProfileRegister(router *gin.RouterGroup) {
    router.GET("/:username", ProfileRetrieve)
    router.POST("/:username/follow", ProfileFollow)
}
""",
        encoding="utf-8",
    )
    (tmp_path / "articles").mkdir()
    (tmp_path / "articles" / "routers.go").write_text(
        """package articles

import "github.com/gin-gonic/gin"

func ArticlesRegister(router *gin.RouterGroup) {
    router.GET("/", ArticleList)
    router.POST("/", ArticleCreate)
    router.GET("/:slug", ArticleRetrieve)
}

func TagsRegister(router *gin.RouterGroup) {
    router.GET("/", TagList)
}
""",
        encoding="utf-8",
    )

    graph = extract_api_from_ast(tmp_path)
    ids = {ep.id for ep in graph.endpoints}

    assert "POST:/api/users" in ids
    assert "POST:/api/users/login" in ids
    assert "GET:/api/user" in ids
    assert "PUT:/api/user" in ids
    assert "GET:/api/profiles/{username}" in ids
    assert "GET:/api/articles" in ids
    assert "POST:/api/articles" in ids
    assert "GET:/api/tags" in ids

    # No cartesian ghost routes and no *_test.go phantom routes
    assert "POST:/api/profiles" not in ids
    assert "POST:/api/user" not in ids
    assert "POST:/api/tags" not in ids
    assert "GET:/test" not in ids


@pytest.mark.asyncio
async def test_http_toolkit_self_healing_and_caching(tmp_path: Path) -> None:
    calls: list[tuple[str, str, str | None, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        auth = request.headers.get("authorization")
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        calls.append((request.method, request.url.path, auth, body))

        if request.url.path == "/api/ping":
            return httpx.Response(404, text="404 page not found")
        if request.url.path == "/api/ping/":
            return httpx.Response(200, json={"message": "pong"})

        if request.url.path == "/api/user":
            if auth == "Token secret-jwt":
                return httpx.Response(200, json={"user": {"username": "alice"}})
            return httpx.Response(401, json={"error": "unauthorized"})

        if request.url.path == "/api/articles" and request.method == "POST":
            if auth != "Token secret-jwt":
                return httpx.Response(401, json={"error": "unauthorized"})
            if isinstance(body, dict) and isinstance(body.get("article"), dict):
                art = body["article"]
                if art.get("title") and art.get("body"):
                    return httpx.Response(201, json={"article": {"slug": "crucible-1", **art}})
            return httpx.Response(422, json={"errors": {"title": ["blank"], "body": ["blank"]}})

        if request.url.path == "/api/broken" and request.method == "POST":
            return httpx.Response(500, json={"error": "real server crash"})

        return httpx.Response(404)

    trace_file = tmp_path / "traces.jsonl"
    writer = AsyncTraceWriter(trace_file)
    transport = httpx.MockTransport(handler)

    async with httpx.AsyncClient(transport=transport) as client:
        tk = CrucibleHTTPToolkit(run_id="test_run", base_url="http://mock.local", client=client, trace_writer=writer)
        m1 = AgentMemory(agent_id="user_0001")
        m1.set_var("auth_token", "secret-jwt")
        m2 = AgentMemory(agent_id="user_0002")
        m2.set_var("auth_token", "secret-jwt")

        # 1. Trailing-slash 404 healing + cache
        e1 = await tk.execute_request(method=HTTPMethod.GET, path="/api/ping", memory=m1, endpoint_id="GET:/api/ping")
        assert e1.status_code == 200
        before_m2 = len(calls)
        e2 = await tk.execute_request(method=HTTPMethod.GET, path="/api/ping", memory=m2, endpoint_id="GET:/api/ping")
        assert e2.status_code == 200
        assert len(calls) - before_m2 == 1  # Hit /api/ping/ on Attempt 1

        # 2. 401 Token fallback on auth_scheme=NONE + shared cache
        u1 = await tk.execute_request(method=HTTPMethod.GET, path="/api/user", memory=m1, endpoint_id="GET:/api/user", auth_scheme=AuthSchemeType.NONE)
        assert u1.status_code == 200
        before_u2 = len(calls)
        u2 = await tk.execute_request(method=HTTPMethod.GET, path="/api/user", memory=m2, endpoint_id="GET:/api/user", auth_scheme=AuthSchemeType.NONE)
        assert u2.status_code == 200
        assert len(calls) - before_u2 == 1  # Sent Token header on Attempt 1

        # 3. Chained 401 + 422 envelope healing + cache
        a1 = await tk.execute_request(method=HTTPMethod.POST, path="/api/articles", memory=m1, endpoint_id="POST:/api/articles", body={})
        assert a1.status_code == 201
        before_a2 = len(calls)
        a2 = await tk.execute_request(method=HTTPMethod.POST, path="/api/articles", memory=m2, endpoint_id="POST:/api/articles", body={})
        assert a2.status_code == 201
        assert len(calls) - before_a2 == 1  # Wrapped & authenticated on Attempt 1

        # 4. Real server 500 is never hidden
        b1 = await tk.execute_request(method=HTTPMethod.POST, path="/api/broken", memory=m1, endpoint_id="POST:/api/broken", body={"x": 1})
        assert b1.status_code == 500

    logged = [json.loads(ln) for ln in trace_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    statuses = [ev["status_code"] for ev in logged]
    assert statuses == [200, 200, 200, 200, 201, 201, 500]


def test_workflow_synthesis_deprioritizes_ping_and_test() -> None:
    prov = SourceProvenance(layer=DiscoveryLayer.TREE_SITTER, file_path="demo.go", confidence=1.0)
    eps = [
        EndpointNode(id="GET:/api/ping", method=HTTPMethod.GET, path="/api/ping", auth=AuthRequirement(scheme=AuthSchemeType.NONE), provenance=prov),
        EndpointNode(id="GET:/test", method=HTTPMethod.GET, path="/test", auth=AuthRequirement(scheme=AuthSchemeType.NONE), provenance=prov),
        EndpointNode(id="GET:/api/articles", method=HTTPMethod.GET, path="/api/articles", auth=AuthRequirement(scheme=AuthSchemeType.NONE), provenance=prov),
        EndpointNode(id="POST:/api/articles", method=HTTPMethod.POST, path="/api/articles", auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT), provenance=prov),
    ]
    graph = CanonicalAPIGraph(metadata=RepoMetadata(repo_name="demo", repo_path="/tmp/demo", target_base_url="http://localhost:8080"), endpoints=eps)
    actions = {
        "browse_ping": ActionMapping(action_id="browse_ping", endpoint_id="GET:/api/ping", method=HTTPMethod.GET, path="/api/ping", roles=["user"], is_public=True, is_write=False),
        "browse_test": ActionMapping(action_id="browse_test", endpoint_id="GET:/test", method=HTTPMethod.GET, path="/test", roles=["user"], is_public=True, is_write=False),
        "browse_articles": ActionMapping(action_id="browse_articles", endpoint_id="GET:/api/articles", method=HTTPMethod.GET, path="/api/articles", roles=["user"], is_public=True, is_write=False),
        "create_articles": ActionMapping(action_id="create_articles", endpoint_id="POST:/api/articles", method=HTTPMethod.POST, path="/api/articles", roles=["user"], is_public=False, is_write=True),
    }
    rc = RoleCatalog(
        repo_name="demo",
        roles={"user": RoleDefinition(name="user", permissions=list(actions.keys()), endpoint_ids=[e.id for e in eps])},
        actions=actions,
    )
    wf_cat = synthesize_default_workflows(graph, rc)
    step_actions = [s.action for wf in wf_cat.workflows for s in wf.steps]
    assert "browse_articles" in step_actions
    assert "create_articles" in step_actions
    assert "browse_ping" not in step_actions
    assert "browse_test" not in step_actions


@pytest.mark.asyncio
async def test_nested_resource_delete_path_preserves_parent_params() -> None:
    from crucible.core.trace_schema import HTTPTraceEvent
    from crucible.sim.policy import BehavioralPolicyEngine
    from crucible.sim.population import PopulationFactory
    from crucible.sim.workflows import WorkflowEngine
    from crucible.sim.world_bus import WorldBus

    prov = SourceProvenance(layer=DiscoveryLayer.TREE_SITTER, file_path="articles/routers.go", confidence=1.0)
    post_ep = EndpointNode(
        id="POST:/api/articles/{slug}/comments",
        method=HTTPMethod.POST,
        path="/api/articles/{slug}/comments",
        auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
        provenance=prov,
    )
    del_ep = EndpointNode(
        id="DELETE:/api/articles/{slug}/comments/{id}",
        method=HTTPMethod.DELETE,
        path="/api/articles/{slug}/comments/{id}",
        auth=AuthRequirement(scheme=AuthSchemeType.BEARER_JWT),
        provenance=prov,
    )
    graph = CanonicalAPIGraph(
        metadata=RepoMetadata(repo_name="demo", repo_path="/tmp/demo", target_base_url="http://127.0.0.1:8080"),
        endpoints=[post_ep, del_ep],
    )
    rc = RoleCatalog(repo_name="demo", roles={"user": RoleDefinition(name="user")}, actions={})
    transport = httpx.MockTransport(lambda _req: httpx.Response(200))
    async with httpx.AsyncClient(transport=transport) as client:
        tk = CrucibleHTTPToolkit(run_id="t1", base_url="http://127.0.0.1:8080", client=client)
        factory = PopulationFactory(run_id="t1", graph=graph, role_catalog=rc, toolkit=tk, seed=1)
        sess = factory.generate_actors({"user": 1})[0]
        engine = WorkflowEngine(
            graph=graph,
            role_catalog=rc,
            toolkit=tk,
            policy=BehavioralPolicyEngine(),
            world_bus=WorldBus(run_id="t1"),
        )
        ev = HTTPTraceEvent(
            run_id="t1",
            agent_id=sess.actor_id,
            persona_name="test",
            step_index=1,
            endpoint_id=post_ep.id,
            method=HTTPMethod.POST,
            url="http://127.0.0.1:8080/api/articles/my-article-slug/comments",
            status_code=201,
            response_body={"comment": {"id": 42, "body": "hello"}},
            latency_ms=1.0,
        )
        await engine._extract_response_state(post_ep, sess, ev)
        assert len(sess.record.created_resources) == 1
        assert sess.record.created_resources[0]["delete_path"] == "/api/articles/my-article-slug/comments/42"


@pytest.mark.asyncio
async def test_transient_db_422_does_not_poison_learned_defaults() -> None:
    attempt = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt
        attempt += 1
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        art = body.get("article") if isinstance(body, dict) else None
        if not isinstance(art, dict) or not (art.get("title") and art.get("description") and art.get("body")):
            return httpx.Response(422, json={"errors": {"title": ["blank"], "description": ["blank"], "body": ["blank"]}})
        # Simulate a single transient SQLite lock error reported as 422 on the 3rd request
        if attempt == 3:
            return httpx.Response(422, json={"errors": {"database": "database is locked"}})
        return httpx.Response(201, json={"article": {"slug": f"slug-{attempt}", **art}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        tk = CrucibleHTTPToolkit(run_id="t_poison", base_url="http://mock.local", client=client)
        m1, m2, m3 = AgentMemory(agent_id="u1"), AgentMemory(agent_id="u2"), AgentMemory(agent_id="u3")

        # 1. Learns {"article": {"title": ..., "description": ..., "body": ...}}
        r1 = await tk.execute_request(method=HTTPMethod.POST, path="/api/articles", memory=m1, endpoint_id="POST:/api/articles", body={})
        assert r1.status_code == 201

        # 2. Hits transient 422 database lock -> surfaces real 422 without poisoning cache
        r2 = await tk.execute_request(method=HTTPMethod.POST, path="/api/articles", memory=m2, endpoint_id="POST:/api/articles", body={})
        assert r2.status_code == 422

        # 3. Subsequent actor still sends the valid learned payload and succeeds
        r3 = await tk.execute_request(method=HTTPMethod.POST, path="/api/articles", memory=m3, endpoint_id="POST:/api/articles", body={})
        assert r3.status_code == 201
        assert "database" not in (r3.request_body or {}).get("article", {})


@pytest.mark.asyncio
async def test_login_422_retries_with_user_envelope() -> None:
    seen_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        seen_bodies.append(body)
        if "user" not in body:
            return httpx.Response(422, json={"errors": {"email": ["can't be blank"], "password": ["can't be blank"]}})
        return httpx.Response(200, json={"user": {"token": "jwt-ok", "email": body["user"]["email"]}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        tk = CrucibleHTTPToolkit(run_id="t_login", base_url="http://mock.local", client=client)
        mem = AgentMemory(agent_id="u_login")
        ev = await tk.execute_request(
            method=HTTPMethod.POST,
            path="/api/users/login",
            memory=mem,
            endpoint_id="POST:/api/users/login",
            body={"email": "u@example.com", "password": "secret"},
        )
        assert ev.status_code == 200
        assert any("user" in b for b in seen_bodies)
