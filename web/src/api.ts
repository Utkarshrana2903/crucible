import type {
  LedgerQueryResponse,
  ProbeResult,
  ReportValidationBundle,
  ReproducerExecResult,
  RunDetail,
  RunSummary,
  TraceRow,
  UploadedPdfVerification,
  VerificationReport,
  RuntimeStatus,
  WorkspaceInfo,
  BenchmarkSuiteStatus,
} from "./types";

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const isForm = init?.body instanceof FormData;
  const headers: Record<string, string> = isForm ? {} : { "Content-Type": "application/json" };
  const res = await fetch(url, {
    headers: { ...headers, ...(init?.headers as Record<string, string> | undefined) },
    ...init,
  });
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const data = await res.json();
      if (data && data.detail) msg = String(data.detail);
    } catch {
      // ignore
    }
    throw new Error(msg);
  }
  return (await res.json()) as T;
}

export const api = {
  listWorkspaces: () => req<WorkspaceInfo[]>("/api/workspaces"),
  openWorkspace: (body: { repo_path: string; target_url: string; label?: string }) =>
    req<WorkspaceInfo>("/api/workspaces/open", { method: "POST", body: JSON.stringify(body) }),
  cloneWorkspace: (body: { repo_url: string; target_url: string; branch?: string; label?: string }) =>
    req<{ action: string; sandbox_path: string; workspace: WorkspaceInfo }>("/api/workspaces/clone", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  removeWorkspace: (id: string) => req<{ removed: boolean }>(`/api/workspaces/${id}`, { method: "DELETE" }),
  probeWorkspace: (id: string, target_url?: string) =>
    req<ProbeResult>(`/api/workspaces/${id}/probe`, {
      method: "POST",
      body: JSON.stringify({ target_url: target_url || null }),
    }),

  getRuntime: (id: string, includeLogs = true) =>
    req<RuntimeStatus>(`/api/workspaces/${id}/runtime?include_logs=${includeLogs ? "true" : "false"}`),
  startRuntime: (
    id: string,
    opts?: { driver?: string; custom_command?: string; compose_files?: string[]; apply_fix?: string }
  ) =>
    req<RuntimeStatus>(`/api/workspaces/${id}/runtime/start`, {
      method: "POST",
      body: JSON.stringify(opts || {}),
    }),
  stopRuntime: (id: string, reset_volumes = false) =>
    req<RuntimeStatus>(`/api/workspaces/${id}/runtime/stop`, {
      method: "POST",
      body: JSON.stringify({ reset_volumes }),
    }),

  // Slice 3: Discovery, Auth Studio & Workflows
  getGraph: (wsId: string) => req<Record<string, any>>(`/api/workspaces/${wsId}/graph`),
  runDiscovery: (
    wsId: string,
    opts: { target_url?: string; use_llm?: boolean; probe_live?: boolean; refresh_roles?: boolean; refresh_workflows?: boolean }
  ) =>
    req<Record<string, any>>(`/api/workspaces/${wsId}/discover`, {
      method: "POST",
      body: JSON.stringify(opts),
    }),
  getRoles: (wsId: string) => req<Record<string, any>>(`/api/workspaces/${wsId}/roles`),
  saveRoles: (wsId: string, payload: Record<string, any>) =>
    req<Record<string, any>>(`/api/workspaces/${wsId}/roles`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  testAuth: (
    wsId: string,
    payload: {
      role: string;
      target_url?: string;
      auth_mode: string;
      static_token?: string;
      static_header?: string;
      verify_profile?: boolean;
    }
  ) =>
    req<Record<string, any>>(`/api/workspaces/${wsId}/auth/test`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getWorkflows: (wsId: string) => req<Record<string, any>>(`/api/workspaces/${wsId}/workflows`),
  saveWorkflows: (wsId: string, payload: Record<string, any>) =>
    req<Record<string, any>>(`/api/workspaces/${wsId}/workflows`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  resynthesizeWorkflows: (wsId: string) =>
    req<Record<string, any>>(`/api/workspaces/${wsId}/workflows/resynthesize`, { method: "POST" }),
  dryRunWorkflow: (wsId: string, opts: { target_url?: string; workflow_id?: string | null; primary_count?: number }) =>
    req<Record<string, any>>(`/api/workspaces/${wsId}/workflows/dry-run`, {
      method: "POST",
      body: JSON.stringify(opts),
    }),

  // Runs
  listRuns: (workspaceId?: string) =>
    req<RunSummary[]>(workspaceId ? `/api/runs?workspace_id=${encodeURIComponent(workspaceId)}` : "/api/runs"),
  getRun: (runId: string) => req<RunDetail>(`/api/runs/${encodeURIComponent(runId)}`),
  getRunTraces: (runId: string, q?: string, status?: string) => {
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (status && status !== "all") params.set("status", status);
    params.set("limit", "100");
    return req<TraceRow[]>(`/api/runs/${encodeURIComponent(runId)}/traces?${params.toString()}`);
  },
  startRun: (payload: {
    workspace_id: string;
    target_url: string;
    roles: Record<string, number>;
    concurrency: number;
    rps: number;
    rounds: number;
    duration: string | null;
    seed: number;
    llm_ratio: number;
    llm_budget: number;
    workflow_id: string | null;
    max_accounts: number;
    allow_non_localhost: boolean;
    confirm_non_localhost: boolean;
    verify: boolean;
    cleanup_via_api: boolean;
    event_timeout?: number;
    contention_pool_size?: number;
  }) => req<RunDetail>("/api/runs/start", { method: "POST", body: JSON.stringify(payload) }),
  abortRun: (runId: string) => req<RunDetail>(`/api/runs/${encodeURIComponent(runId)}/abort`, { method: "POST" }),

  // Central Benchmark Ledger
  getBenchmarkLedger: () => req<Record<string, any>>(`/api/benchmark-ledger`),
  syncBenchmarkLedger: () => req<Record<string, any>>(`/api/benchmark-ledger/sync`, { method: "POST" }),

  // Protocol v1.0 Benchmark Suite
  getBenchmarkSuiteStatus: () => req<BenchmarkSuiteStatus>("/api/benchmark-suite/status"),
  initBenchmarkTarget: (payload: {
    workspace_id: string;
    name?: string;
    group?: string;
    language?: string;
    framework?: string;
  }) =>
    req<Record<string, any>>("/api/benchmark-suite/init-target", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  archiveBenchmarkRun: (payload: {
    run_id: string;
    target: string;
    stage: string;
    seed: number;
    db_reset_verified?: boolean;
  }) =>
    req<Record<string, any>>("/api/benchmark-suite/archive-run", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  getFindingRegister: () => req<{ unique_findings: number; total_occurrences: number; confirmed: number; false_positive: number; findings: import('./types').FindingRegisterItem[] }>('/api/benchmark-ledger/findings'),
  adjudicateFinding: (fingerprint: string, status: string, note = '') => req<{ ok: boolean; finding_register: import('./types').FindingRegisterItem[] }>('/api/benchmark-ledger/findings/adjudicate', { method: 'POST', body: JSON.stringify({ fingerprint, status, note }) }),
  analyzeBenchmarkSuite: () =>
    req<{ row_count: number; csv_path: string; json_path: string }>("/api/benchmark-suite/analyze", {
      method: "POST",
    }),

  // Test Findings & Compare
  getFindings: (runId: string) => req<Record<string, any>>(`/api/runs/${encodeURIComponent(runId)}/findings`),
  compareRuns: (runId: string, baselineRunId: string) =>
    req<Record<string, any>>(`/api/runs/${encodeURIComponent(runId)}/findings/compare?baseline_run_id=${encodeURIComponent(baselineRunId)}`),

  // Slice 2: Verification & Reports
  getVerification: (runId: string) => req<VerificationReport>(`/api/runs/${encodeURIComponent(runId)}/verify`),
  runReproducer: (runId: string, filename: string, target_url?: string) =>
    req<ReproducerExecResult>(`/api/runs/${encodeURIComponent(runId)}/reproducers/${encodeURIComponent(filename)}/run`, {
      method: "POST",
      body: JSON.stringify({ target_url: target_url || null, allow_non_localhost: false }),
    }),
  validateReports: (runId: string) =>
    req<ReportValidationBundle>(`/api/runs/${encodeURIComponent(runId)}/reports/validate`),
  generateReports: (runId: string, mode: "grouped" | "full" | "both") =>
    req<Record<string, unknown>>(`/api/runs/${encodeURIComponent(runId)}/reports/generate`, {
      method: "POST",
      body: JSON.stringify({ mode }),
    }),
  verifyUploadedPdf: (file: File, expectedSha256?: string) => {
    const fd = new FormData();
    fd.append("file", file);
    if (expectedSha256?.trim()) fd.append("expected_sha256", expectedSha256.trim());
    return req<UploadedPdfVerification>("/api/reports/verify-upload", { method: "POST", body: fd });
  },
  queryLedger: (
    runId: string,
    opts: { pdf?: string; entity?: string; agent_id?: string; action_kind?: string; endpoint_contains?: string; top_n?: number }
  ) => {
    const p = new URLSearchParams();
    if (opts.pdf) p.set("pdf", opts.pdf);
    if (opts.entity) p.set("entity", opts.entity);
    if (opts.agent_id) p.set("agent_id", opts.agent_id);
    if (opts.action_kind) p.set("action_kind", opts.action_kind);
    if (opts.endpoint_contains) p.set("endpoint_contains", opts.endpoint_contains);
    if (opts.top_n) p.set("top_n", String(opts.top_n));
    return req<LedgerQueryResponse>(`/api/runs/${encodeURIComponent(runId)}/ledger/query?${p.toString()}`);
  },
};
