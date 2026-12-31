import { useEffect, useState } from "react";
import {
  Radar,
  KeyRound,
  Save,
  Play,
  CheckCircle2,
  AlertTriangle,
  Plus,
  Trash2,
  Search,
  Upload,
} from "lucide-react";
import type { WorkspaceInfo } from "../types";
import { api } from "../api";
import { ColHead, InfoTip } from "./InfoTip";

function methodBadge(method: string): string {
  const m = String(method || "").toUpperCase().replace("HTTPMETHOD.", "");
  if (m === "GET") return "border-emerald-500/30 bg-emerald-500/10 text-emerald-400";
  if (m === "POST") return "border-amber-500/30 bg-amber-500/10 text-amber-400";
  if (m === "DELETE") return "border-rose-500/30 bg-rose-500/10 text-rose-400";
  return "border-white/15 bg-white/5 text-slate-300";
}

export function DiscoveryAuthView({
  workspace,
  onWorkspaceMutated,
}: {
  workspace: WorkspaceInfo | null;
  onWorkspaceMutated: () => Promise<void>;
}) {
  const [graph, setGraph] = useState<Record<string, any> | null>(null);
  const [rolesDoc, setRolesDoc] = useState<Record<string, any> | null>(null);
  const [selectedRoleIdx, setSelectedRoleIdx] = useState(0);
  const [epSearch, setEpSearch] = useState("");
  const [discovering, setDiscovering] = useState(false);
  const [useLlm, setUseLlm] = useState(false);
  const [probeLive, setProbeLive] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saveMsg, setSaveMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [authMode, setAuthMode] = useState<"dynamic" | "seeded" | "static_token" | "no_auth">("dynamic");
  const [staticToken, setStaticToken] = useState("");
  const [staticHeader, setStaticHeader] = useState("Authorization");
  const [testingAuth, setTestingAuth] = useState(false);
  const [authTestRes, setAuthTestRes] = useState<Record<string, any> | null>(null);

  async function loadAll(wsId: string) {
    setError(null);
    const [g, r] = await Promise.all([api.getGraph(wsId), api.getRoles(wsId)]);
    setGraph(g);
    setRolesDoc(r);
    setSelectedRoleIdx(0);
    setAuthTestRes(null);
  }

  useEffect(() => {
    if (!workspace) {
      setGraph(null);
      setRolesDoc(null);
      return;
    }
    loadAll(workspace.id).catch((err) => setError(err instanceof Error ? err.message : String(err)));
  }, [workspace?.id]);

  const rolesList: Array<Record<string, any>> = rolesDoc?.roles || [];
  const activeRole = rolesList[selectedRoleIdx] || null;
  const endpoints: Array<Record<string, any>> = graph?.endpoints || [];
  const edges: Array<Record<string, any>> = graph?.edges || [];

  useEffect(() => {
    if (!activeRole) return;
    const savedTok = typeof activeRole.static_token === "string" ? activeRole.static_token : "";
    const savedHdr = typeof activeRole.static_header === "string" && activeRole.static_header ? activeRole.static_header : "Authorization";
    setStaticToken(savedTok);
    setStaticHeader(savedHdr);
    if (savedTok) {
      setAuthMode("static_token");
    } else if (Array.isArray(activeRole.seeded_accounts) && activeRole.seeded_accounts.length > 0) {
      setAuthMode("seeded");
    } else if (activeRole.register_endpoint_id || activeRole.login_endpoint_id) {
      setAuthMode("dynamic");
    } else {
      setAuthMode("no_auth");
    }
    setAuthTestRes(null);
  }, [selectedRoleIdx, activeRole?.name]);

  function updateRoleField(field: string, value: any) {
    if (!rolesDoc || !activeRole) return;
    const nextRoles = rolesList.map((r, i) => (i === selectedRoleIdx ? { ...r, [field]: value } : r));
    setRolesDoc({ ...rolesDoc, roles: nextRoles });
    setSaveMsg(null);
  }

  async function handleDiscover() {
    if (!workspace) return;
    setDiscovering(true);
    setError(null);
    setSaveMsg(null);
    try {
      const res = await api.runDiscovery(workspace.id, {
        target_url: workspace.target_url,
        use_llm: useLlm,
        probe_live: probeLive,
      });
      await loadAll(workspace.id);
      await onWorkspaceMutated();
      setSaveMsg(
        `Discovered ${res.endpoint_count} endpoints, ${res.edge_count} edges, ${res.role_count} roles in ${res.elapsed_ms}ms.`
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setDiscovering(false);
    }
  }

  async function handleSaveRoles() {
    if (!workspace || !rolesDoc) return;
    setSaving(true);
    setError(null);
    setSaveMsg(null);
    try {
      const updated = await api.saveRoles(workspace.id, rolesDoc);
      setRolesDoc(updated);
      await onWorkspaceMutated();
      setSaveMsg("Saved .crucible/roles.yaml cleanly.");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  async function handleTestAuth() {
    if (!workspace || !activeRole) return;
    setTestingAuth(true);
    setError(null);
    setAuthTestRes(null);
    try {
      const res = await api.testAuth(workspace.id, {
        role: activeRole.name,
        target_url: workspace.target_url,
        auth_mode: authMode,
        static_token: authMode === "static_token" ? staticToken : undefined,
        static_header: staticHeader,
        verify_profile: true,
      });
      setAuthTestRes(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setTestingAuth(false);
    }
  }

  function handleImportSeededJson(file: File | undefined) {
    if (!file || !activeRole) return;
    file.text().then((txt) => {
      try {
        const parsed = JSON.parse(txt);
        if (Array.isArray(parsed)) {
          updateRoleField("seeded_accounts", parsed);
          setAuthMode("seeded");
          setSaveMsg(`Loaded ${parsed.length} seeded accounts from ${file.name} (click Save roles.yaml to persist).`);
        } else {
          setError("Seeded JSON must be an array of account objects.");
        }
      } catch (e) {
        setError(`Invalid JSON file: ${e instanceof Error ? e.message : String(e)}`);
      }
    });
  }

  if (!workspace) {
    return (
      <div className="rounded-lg border border-dashed border-white/10 p-12 text-center text-xs text-slate-500">
        Select a workspace first to inspect its API graph and roles.
      </div>
    );
  }

  const filteredEps = endpoints.filter((ep) => {
    if (!epSearch.trim()) return true;
    const q = epSearch.trim().toLowerCase();
    return `${ep.method || ""} ${ep.path || ""} ${ep.id || ""}`.toLowerCase().includes(q);
  });

  const seededList: Array<Record<string, any>> = Array.isArray(activeRole?.seeded_accounts) ? activeRole.seeded_accounts : [];

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-white">Discovery &amp; Auth Studio</h1>
          <p className="text-xs text-slate-400 mt-1">
            Inspect discovered API endpoints &amp; data-flow edges, configure 4-mode role authentication, and run a 1-Agent Auth Sanity Check.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <label className="flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer">
            <input type="checkbox" checked={probeLive} onChange={(e) => setProbeLive(e.target.checked)} className="accent-emerald-500" />
            Live OpenAPI
            <InfoTip text="Probes <target>/openapi.json on your live server first for exact request/response schemas before falling back to static AST parsing." />
          </label>
          <label className="flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer">
            <input type="checkbox" checked={useLlm} onChange={(e) => setUseLlm(e.target.checked)} className="accent-emerald-500" />
            LLM Synthesis
            <InfoTip text="Optionally asks your configured LLM to infer extra cross-endpoint data-flow edges and candidate domain invariants." />
          </label>
          <button
            onClick={handleDiscover}
            disabled={discovering}
            className="inline-flex items-center gap-1.5 rounded-md bg-emerald-500 hover:bg-emerald-400 disabled:opacity-40 px-3.5 py-2 text-xs font-semibold text-[#0A140F] cursor-pointer"
          >
            <Radar className="w-3.5 h-3.5" />
            {discovering ? "Discovering..." : "Run Discovery"}
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-300">{error}</div>
      )}
      {saveMsg && (
        <div className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-300">{saveMsg}</div>
      )}

      {/* Endpoints & Dependency Edges */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <div className="xl:col-span-8 rounded-lg border border-white/[0.08] bg-[#15181E] overflow-hidden">
          <div className="px-4 py-3 border-b border-white/[0.06] flex flex-wrap items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-200">
              Discovered Endpoints ({endpoints.length})
              <InfoTip text="Every HTTP route extracted from OpenAPI or Tree-sitter static source analysis, saved in .crucible/api_graph.json." />
            </span>
            <div className="relative">
              <Search className="w-3 h-3 text-slate-500 absolute left-2.5 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                value={epSearch}
                onChange={(e) => setEpSearch(e.target.value)}
                placeholder="Filter path or method..."
                className="pl-7 pr-2.5 py-1.5 rounded border border-white/10 bg-[#0E1013] text-xs mono-num text-white placeholder:text-slate-600 focus:outline-none"
              />
            </div>
          </div>
          <div className="overflow-x-auto max-h-[320px]">
            <table className="w-full text-left text-xs mono-num">
              <thead className="sticky top-0 bg-[#1A1E26] text-[10px] uppercase text-slate-400">
                <tr>
                  <th className="py-2.5 px-3 font-medium">
                    <ColHead label="Method" tip="HTTP verb (GET, POST, PUT, PATCH, DELETE) for this discovered route." />
                  </th>
                  <th className="py-2.5 px-3 font-medium">
                    <ColHead label="Path" tip="URL route template including path parameters like {order_id} or {movie_id}." />
                  </th>
                  <th className="py-2.5 px-3 font-medium">
                    <ColHead label="Auth" tip="Detected authentication scheme (bearer JWT, cookie, API key, or public)." />
                  </th>
                  <th className="py-2.5 px-3 font-medium">
                    <ColHead label="Flags" tip="WRITE marks state-mutating routes; RACE flags endpoints susceptible to concurrency collisions (e.g. bookings, checkout)." />
                  </th>
                  <th className="py-2.5 px-3 font-medium">
                    <ColHead label="Source" tip="Discovery layer that found this route: OpenAPI schema, Tree-sitter static AST, or LLM synthesis." />
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/[0.04]">
                {filteredEps.map((ep) => {
                  const m = String(ep.method || "").replace("HTTPMethod.", "");
                  const authScheme = ep.auth?.scheme || (ep.auth?.required ? "required" : "public");
                  const isWrite = Boolean(ep.chaos?.is_write);
                  const isRace = Boolean(ep.chaos?.race_candidate);
                  const src = ep.provenance?.layer || ep.discovery_layer || "-";
                  return (
                    <tr key={ep.id} className="hover:bg-white/[0.02]">
                      <td className="py-2 px-3">
                        <span className={`px-1.5 py-0.5 rounded border text-[10px] ${methodBadge(m)}`}>{m}</span>
                      </td>
                      <td className="py-2 px-3 text-slate-200">{ep.path}</td>
                      <td className="py-2 px-3 text-slate-400">{String(authScheme).replace("AuthSchemeType.", "")}</td>
                      <td className="py-2 px-3">
                        <div className="flex gap-1">
                          {isWrite && <span className="px-1.5 py-0.5 rounded bg-amber-500/10 text-amber-400 text-[9px]">WRITE</span>}
                          {isRace && <span className="px-1.5 py-0.5 rounded bg-rose-500/10 text-rose-400 text-[9px]">RACE</span>}
                        </div>
                      </td>
                      <td className="py-2 px-3 text-slate-500">{String(src).replace("DiscoveryLayer.", "")}</td>
                    </tr>
                  );
                })}
                {filteredEps.length === 0 && (
                  <tr>
                    <td colSpan={5} className="py-8 text-center text-slate-500">
                      No endpoints discovered yet. Click <strong>Run Discovery</strong> above.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="xl:col-span-4 rounded-lg border border-white/[0.08] bg-[#15181E] overflow-hidden">
          <div className="px-4 py-3 border-b border-white/[0.06] flex items-center gap-1.5 text-xs font-medium text-slate-200">
            Data-Flow Edges ({edges.length})
            <InfoTip text="Producer -> Consumer dependencies showing which response field from an earlier endpoint (e.g. id or order_id) feeds into a later endpoint's path or body." />
          </div>
          <div className="max-h-[320px] overflow-y-auto p-3 space-y-2.5 mono-num text-[11px]">
            {edges.slice(0, 50).map((ed, i) => (
              <div key={i} className="rounded-md border border-white/[0.07] bg-[#0E1013] p-2.5 space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-slate-200 truncate" title={ed.source_label}>
                    {ed.source_label || ed.source_endpoint || ed.source || "(unknown source)"}
                  </span>
                  {ed.confidence_val != null && (
                    <span className="text-[10px] text-slate-500 shrink-0">{Math.round(ed.confidence_val * 100)}%</span>
                  )}
                </div>
                <div className="flex items-center gap-2 text-[10px]">
                  <span className="px-1.5 py-0.5 rounded bg-emerald-500/10 border border-emerald-500/25 text-emerald-400 truncate">
                    &rarr; {ed.field_label || ed.field || "dependency"} &rarr;
                  </span>
                  {ed.edge_type_label && (
                    <span className="text-slate-500 uppercase text-[9px] shrink-0">{ed.edge_type_label}</span>
                  )}
                </div>
                <div className="text-slate-300 truncate" title={ed.target_label}>
                  {ed.target_label || ed.target_endpoint || ed.target || "(unknown target)"}
                </div>
                {ed.reason_label && (
                  <div className="text-[10px] text-slate-500 font-sans truncate" title={ed.reason_label}>
                    {ed.reason_label}
                  </div>
                )}
              </div>
            ))}
            {edges.length === 0 && (
              <div className="py-8 text-center text-slate-500">No dependency edges recorded.</div>
            )}
          </div>
        </div>
      </div>

      {/* Role & 4-Mode Auth Studio */}
      <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-5 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <KeyRound className="w-4 h-4 text-emerald-400" />
            <h2 className="text-sm font-semibold text-white">Role &amp; Auth Studio</h2>
            <InfoTip text="Maps each actor role (e.g. customer, merchant, rider) to its register/login/profile endpoints or pre-seeded account roster in .crucible/roles.yaml." />
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={() => {
                if (!rolesDoc) return;
                const next = [
                  ...rolesList,
                  {
                    name: `role_${rolesList.length + 1}`,
                    description: "",
                    register_endpoint_id: null,
                    login_endpoint_id: null,
                    profile_endpoint_id: null,
                    delete_account_endpoint_id: null,
                    seeded_accounts: [],
                    registration_payload_overrides: {},
                    locked_by_human: true,
                  },
                ];
                setRolesDoc({ ...rolesDoc, roles: next });
                setSelectedRoleIdx(next.length - 1);
              }}
              className="inline-flex items-center gap-1 rounded border border-white/10 bg-[#1E222B] hover:bg-[#272C38] px-2.5 py-1.5 text-xs text-slate-200 cursor-pointer"
            >
              <Plus className="w-3 h-3" /> Add Role
            </button>
            <button
              onClick={handleSaveRoles}
              disabled={saving || !rolesDoc}
              className="inline-flex items-center gap-1.5 rounded bg-emerald-500 hover:bg-emerald-400 disabled:opacity-40 px-3 py-1.5 text-xs font-semibold text-[#0A140F] cursor-pointer"
            >
              <Save className="w-3.5 h-3.5" />
              {saving ? "Saving..." : "Save roles.yaml"}
            </button>
          </div>
        </div>

        <div className="flex flex-wrap gap-2">
          {rolesList.map((r, i) => (
            <button
              key={`${r.name}-${i}`}
              onClick={() => setSelectedRoleIdx(i)}
              className={`px-3 py-1.5 rounded-md border text-xs mono-num cursor-pointer transition ${
                i === selectedRoleIdx
                  ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-400"
                  : "border-white/10 bg-[#0E1013] text-slate-400 hover:text-slate-200"
              }`}
            >
              {r.name}
              {Array.isArray(r.seeded_accounts) && r.seeded_accounts.length > 0 ? ` (${r.seeded_accounts.length} seeded)` : ""}
            </button>
          ))}
          {rolesList.length === 0 && <div className="text-xs text-slate-500">No roles inferred yet.</div>}
        </div>

        {activeRole && (
          <div className="grid grid-cols-1 xl:grid-cols-12 gap-5 pt-2 border-t border-white/[0.06]">
            <div className="xl:col-span-7 space-y-4">
              <div>
                <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wider text-slate-400 mb-2">
                  Auth Strategy Mode
                  <InfoTip text="Choose how agents authenticate: Dynamic Register creates fresh accounts on the fly; Seeded Pool logs into fixed test accounts; Static Token uses one shared API key/JWT; No-Auth tests public routes." />
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                  {[
                    { id: "dynamic", label: "Dynamic Register" },
                    { id: "seeded", label: "Seeded Pool" },
                    { id: "static_token", label: "Static Token" },
                    { id: "no_auth", label: "No-Auth / Public" },
                  ].map((m) => (
                    <button
                      key={m.id}
                      type="button"
                      onClick={() => {
                        setAuthMode(m.id as any);
                        if (m.id !== "static_token" && activeRole.static_token) {
                          setStaticToken("");
                          updateRoleField("static_token", null);
                        }
                      }}
                      className={`px-2.5 py-2 rounded border text-xs font-medium cursor-pointer transition ${
                        authMode === m.id
                          ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-400"
                          : "border-white/10 bg-[#0E1013] text-slate-400 hover:text-slate-200"
                      }`}
                    >
                      {m.label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                {[
                  { key: "register_endpoint_id", label: "Register Endpoint", tip: "POST route used to create new synthetic accounts for this role." },
                  { key: "login_endpoint_id", label: "Login Endpoint", tip: "POST route used to exchange credentials for a session cookie or Bearer JWT." },
                  { key: "profile_endpoint_id", label: "Profile Endpoint", tip: "GET route called after login to confirm the token works and capture actor profile metadata." },
                  { key: "delete_account_endpoint_id", label: "Delete Account Endpoint", tip: "Optional DELETE route called when API Cleanup is enabled to remove synthetic accounts after a run." },
                ].map((f) => (
                  <div key={f.key}>
                    <label className="flex items-center gap-1 text-[11px] uppercase tracking-wider text-slate-400 mb-1">
                      {f.label}
                      <InfoTip text={f.tip} />
                    </label>
                    <select
                      value={activeRole[f.key] || ""}
                      onChange={(e) => updateRoleField(f.key, e.target.value || null)}
                      className="w-full mono-num text-sm rounded-md border border-white/10 bg-[#0E1013] px-3 py-2 text-slate-200 focus:outline-none focus:border-emerald-500/60"
                    >
                      <option value="">(none)</option>
                      {endpoints.map((ep) => (
                        <option key={ep.id} value={ep.id}>
                          {ep.id}
                        </option>
                      ))}
                    </select>
                  </div>
                ))}
              </div>

              {authMode === "static_token" && (
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 rounded-md border border-white/10 bg-[#0E1013] p-3">
                  <div>
                    <label className="block text-[11px] text-slate-400 mb-1">Header Name</label>
                    <input
                      type="text"
                      value={staticHeader}
                      onChange={(e) => {
                        const v = e.target.value;
                        setStaticHeader(v);
                        updateRoleField("static_header", v || "Authorization");
                      }}
                      className="w-full mono-num text-xs rounded border border-white/10 bg-[#15181E] px-2.5 py-1.5 text-white"
                    />
                  </div>
                  <div className="sm:col-span-2">
                    <label className="block text-[11px] text-slate-400 mb-1">Bearer Token / Basic Auth / API Key</label>
                    <input
                      type="password"
                      value={staticToken}
                      onChange={(e) => {
                        const v = e.target.value;
                        setStaticToken(v);
                        updateRoleField("static_token", v || null);
                      }}
                      placeholder="Basic <base64>, Bearer <jwt>, or API key (saved to roles.yaml)"
                      className="w-full mono-num text-xs rounded border border-white/10 bg-[#15181E] px-2.5 py-1.5 text-white"
                    />
                  </div>
                </div>
              )}

              {authMode === "seeded" && (
                <div className="rounded-md border border-white/[0.08] bg-[#0E1013] p-3 space-y-2.5">
                  <div className="flex items-center justify-between">
                    <span className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-300">
                      Seeded Account Pool ({seededList.length})
                      <InfoTip text="Fixed test logins (plus any extra fields like merchant_id or zone_id) injected straight into actor memory at startup." />
                    </span>
                    <div className="flex items-center gap-2">
                      <label className="inline-flex items-center gap-1 rounded border border-white/10 bg-[#15181E] px-2.5 py-1 text-[11px] text-slate-300 cursor-pointer hover:bg-white/5">
                        <Upload className="w-3 h-3" /> Import JSON
                        <input
                          type="file"
                          accept=".json,application/json"
                          className="hidden"
                          onChange={(e) => handleImportSeededJson(e.target.files?.[0])}
                        />
                      </label>
                      <button
                        type="button"
                        onClick={() =>
                          updateRoleField("seeded_accounts", [
                            ...seededList,
                            { email: `${activeRole.name}_${seededList.length + 1}@example.com`, password: "Password123!" },
                          ])
                        }
                        className="inline-flex items-center gap-1 text-[11px] text-emerald-400 cursor-pointer"
                      >
                        <Plus className="w-3 h-3" /> Row
                      </button>
                    </div>
                  </div>
                  <div className="max-h-[180px] overflow-y-auto space-y-1.5 mono-num text-xs">
                    {seededList.slice(0, 25).map((acc, idx) => (
                      <div key={idx} className="flex items-center gap-2 bg-[#15181E] px-2.5 py-1.5 rounded border border-white/[0.04]">
                        <input
                          type="text"
                          value={acc.email || acc.username || ""}
                          onChange={(e) => {
                            const next = seededList.map((a, i) => (i === idx ? { ...a, email: e.target.value } : a));
                            updateRoleField("seeded_accounts", next);
                          }}
                          className="flex-1 bg-transparent text-slate-200 focus:outline-none"
                          placeholder="email"
                        />
                        <input
                          type="text"
                          value={acc.password || ""}
                          onChange={(e) => {
                            const next = seededList.map((a, i) => (i === idx ? { ...a, password: e.target.value } : a));
                            updateRoleField("seeded_accounts", next);
                          }}
                          className="w-28 bg-transparent text-slate-400 focus:outline-none"
                          placeholder="password"
                        />
                        <button
                          type="button"
                          onClick={() => updateRoleField("seeded_accounts", seededList.filter((_, i) => i !== idx))}
                          className="text-slate-500 hover:text-rose-400 cursor-pointer"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    ))}
                    {seededList.length > 25 && (
                      <div className="text-[11px] text-slate-500 text-center py-1">
                        Showing 25 of {seededList.length} seeded accounts
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>

            <div className="xl:col-span-5 rounded-md border border-white/[0.08] bg-[#0E1013] p-4 flex flex-col justify-between gap-4">
              <div className="space-y-3">
                <div className="flex items-center justify-between">
                  <div>
                    <div className="inline-flex items-center gap-1.5 text-xs font-semibold text-white">
                      1-Agent Auth Sanity Check
                      <InfoTip text="Spawns a single actor of the selected role, calls Register -> Login -> Profile against your live target, and shows whether authentication succeeded." />
                    </div>
                    <div className="text-[11px] text-slate-500 mono-num mt-0.5">
                      role: {activeRole.name} &middot; {workspace.target_url}
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={handleTestAuth}
                    disabled={testingAuth}
                    className="inline-flex items-center gap-1.5 rounded-md bg-white/10 hover:bg-white/15 px-3 py-1.5 text-xs font-medium text-white cursor-pointer disabled:opacity-40"
                  >
                    <Play className="w-3 h-3 fill-current text-emerald-400" />
                    {testingAuth ? "Testing..." : "Test Auth"}
                  </button>
                </div>

                {authTestRes ? (
                  <div className="space-y-2 pt-2 border-t border-white/[0.06] text-xs">
                    <div className="flex items-center justify-between">
                      <span className="flex items-center gap-1.5 font-medium">
                        {authTestRes.passed ? (
                          <>
                            <CheckCircle2 className="w-4 h-4 text-emerald-400" />
                            <span className="text-emerald-400">AUTH PASSED</span>
                          </>
                        ) : (
                          <>
                            <AlertTriangle className="w-4 h-4 text-rose-400" />
                            <span className="text-rose-400">AUTH FAILED</span>
                          </>
                        )}
                      </span>
                      <span className="mono-num text-[11px] text-slate-400">{authTestRes.elapsed_ms}ms</span>
                    </div>
                    <div className="space-y-1.5 mono-num text-[11px]">
                      {(authTestRes.steps || []).map((st: any, i: number) => (
                        <div key={i} className="rounded border border-white/[0.06] bg-[#15181E] p-2">
                          <div className="flex items-center justify-between">
                            <span className="text-slate-200">{st.step}</span>
                            <span className={st.ok ? "text-emerald-400" : "text-rose-400"}>
                              {st.status_code ? `HTTP ${st.status_code}` : st.ok ? "OK" : "FAIL"}
                            </span>
                          </div>
                          {(st.detail || st.snippet) && (
                            <div className="text-[10px] text-slate-400 mt-1 break-all">{st.detail || st.snippet}</div>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                ) : (
                  <div className="text-xs text-slate-500 py-8 text-center">
                    Click <strong>Test Auth</strong> to verify registration, login token capture, and profile access with a single actor before scaling.
                  </div>
                )}
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
