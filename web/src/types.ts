export interface WorkflowSummary {
  id: string;
  name: string;
  roles: string[];
  step_count: number;
  approved: boolean;
  uses_world_bus: boolean;
}

export interface WorkspaceInfo {
  id: string;
  name: string;
  repo_path: string;
  target_url: string;
  exists: boolean;
  has_api_graph: boolean;
  has_roles: boolean;
  has_workflows: boolean;
  endpoint_count: number;
  roles: string[];
  role_defaults: Record<string, number>;
  workflows: WorkflowSummary[];
  run_count: number;
  last_run_id: string | null;
  last_run_at: string | null;
}

export interface ProbeResult {
  target_url: string;
  is_localhost: boolean;
  reachable: boolean;
  status_code: number | null;
  latency_ms: number | null;
  health_ok: boolean;
  health_path: string | null;
  openapi_ok: boolean;
  openapi_endpoint_count: number;
  ollama_ok: boolean;
  ollama_models: string[];
  error: string | null;
}

export interface FindingItem {
  id: string;
  severity: string;
  category: string;
  endpoint: string;
  agent: string;
  title: string;
}

export interface RichFinding extends FindingItem {
  trace_steps: string | null;
  description: string;
  evidence: Record<string, unknown> | string | null;
  reproducers: string[];
}

export interface ReproducerFile {
  name: string;
  kind: "pytest" | "curl" | "other";
  size_bytes: number;
  content: string;
}

export interface VerificationReport {
  run_id: string;
  workspace_name: string;
  target_url: string;
  has_report: boolean;
  stage4_status: string | null;
  invariants_summary: Record<string, number>;
  findings: RichFinding[];
  reproducers: ReproducerFile[];
  raw_markdown: string;
}

export interface ReproducerExecResult {
  run_id: string;
  filename: string;
  target_url: string;
  exit_code: number;
  passed: boolean;
  elapsed_ms: number;
  stdout: string;
  stderr: string;
}

export interface GateCheck {
  check: string;
  passed: boolean;
  detail?: string;
}

export interface PdfValidationEntry {
  filename: string;
  layout: string;
  size_bytes: number;
  page_count: number | null;
  passed: boolean;
  passed_count: number;
  total_checks: number;
  sha256: string | null;
  bookmark_count?: number | null;
  checks: GateCheck[];
  manifest: Record<string, unknown>;
}

export interface ReportFileInfo {
  name: string;
  kind: string;
  layout: string | null;
  size_bytes: number;
}

export interface ReportValidationBundle {
  run_id: string;
  workspace_name: string;
  canonical: {
    passed: boolean;
    passed_count: number;
    total_checks: number;
    checks: GateCheck[];
    error: string | null;
  };
  pdfs: PdfValidationEntry[];
  files: ReportFileInfo[];
}

export interface UploadedPdfVerification {
  filename: string;
  size_bytes: number;
  passed: boolean;
  passed_count: number;
  total_checks: number;
  page_count: number | null;
  sha256: string | null;
  manifest: Record<string, unknown>;
  checks: GateCheck[];
}

export interface LedgerQueryResponse {
  run_id: string;
  pdf_filename: string;
  result: Record<string, unknown>;
}

export interface RunArtifactInfo {
  name: string;
  kind: string;
  size_bytes: number;
}

export interface EndpointStat {
  endpoint: string;
  hits: number;
  errors: number;
  p50_ms: number;
  p95_ms: number;
  max_ms: number;
}

export interface SeriesPoint {
  t: number;
  rps: number;
  p50_ms: number;
  p95_ms: number;
  reqs: number;
  wb_depth: number;
}

export interface TraceRow {
  ts: string | null;
  agent_id: string | null;
  method: string | null;
  endpoint_id: string | null;
  status_code: number | null;
  latency_ms: number | null;
}

export interface RunSummary {
  run_id: string;
  workspace_id: string;
  workspace_name: string;
  repo_path: string;
  target_url: string | null;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  elapsed_seconds: number;
  population_total: number;
  authenticated: number;
  retired: number;
  failed_actors: number;
  total_requests: number;
  achieved_rps: number;
  p50_ms: number;
  p95_ms: number;
  workflows_started: number;
  workflows_completed: number;
  workflows_failed: number;
  action_failure_rate: number;
  world_bus_published: number;
  world_bus_processed: number;
  world_bus_dropped: number;
  status_2xx: number;
  status_3xx: number;
  status_4xx: number;
  status_5xx: number;
  network_errors: number;
  stage4_status: string | null;
  findings_critical: number;
  findings_high: number;
  findings_medium: number;
  has_grouped_pdf: boolean;
  has_full_pdf: boolean;
  has_reproducers: boolean;
  has_report_md: boolean;
  error: string | null;
  source: string;
}

export interface RunDetail extends RunSummary {
  roles: Record<string, number>;
  concurrency: number | null;
  rps_cap: number | null;
  seed: number | null;
  llm_ratio: number | null;
  process_rss_mb: number | null;
  findings: FindingItem[];
  artifacts: RunArtifactInfo[];
  endpoints: EndpointStat[];
  world_bus_queues: Record<string, number>;
  series: SeriesPoint[];
  recent_traces: TraceRow[];
  notes: string[];
}

export interface RuntimeDetection {
  default_driver: "compose" | "dockerfile" | "native";
  available_drivers: ("compose" | "dockerfile" | "native")[];
  compose_files: string[];
  dockerfile: string | null;
  auto_dockerfile?: boolean;
  auto_docker_stack?: string | null;
  dockerfile_port: number;
  native_stack: string | null;
  native_command: string | null;
  native_port: number;
  has_env: boolean;
  env_example: string | null;
}

export interface RuntimeDiagnostic {
  code: string;
  title: string;
  detail: string;
  fix_id: string | null;
  fix_label: string | null;
}

export interface RuntimeStatus {
  workspace_id: string;
  state: "idle" | "preparing" | "building" | "starting" | "probing" | "ready" | "stopping" | "failed";
  driver: "compose" | "dockerfile" | "native";
  active_command: string | null;
  target_url: string | null;
  ports: number[];
  services: { name: string; state: string; ports: number[] }[];
  error: string | null;
  diagnostic: RuntimeDiagnostic | null;
  started_at: string | null;
  updated_at: string;
  log_count: number;
  logs?: string[];
  detection: RuntimeDetection;
}

export interface BenchmarkRegistryTarget {
  order: number;
  slug: string;
  name: string;
  group: string;
  repo_url: string;
  language: string;
  framework: string;
  database: string;
  auth: string;
  flagship_10000x3?: boolean;
  intentionally_vulnerable?: boolean;
}

export interface BenchmarkInitializedTarget {
  slug: string;
  group: string | null;
  repo_path: string | null;
  detected_language: string | null;
  detected_framework: string | null;
  lang_fw_detection_grade: string | null;
  target_sha: string | null;
  recorded_at: string | null;
  archived_run_count: number;
  archived_runs: { stage: string; run_folder: string; path: string }[];
}

export interface BenchmarkSuiteStatus {
  protocol_version: string;
  suite_dir: string;
  registry: BenchmarkRegistryTarget[];
  initialized_targets: Record<string, BenchmarkInitializedTarget>;
  archived_runs_total: number;
  master_row_count: number;
  master_rows: Record<string, unknown>[];
}

export interface FindingRegisterItem {
  finding_id: string;
  fingerprint: string;
  workspace_name: string;
  severity: string;
  category: string;
  endpoint: string;
  title: string;
  occurrences: number;
  unique_runs: number;
  first_seen_run: string;
  last_seen_run: string;
  reproducer_runs: number;
  status: "generated" | "reproducer_exported" | "confirmed" | "false_positive" | string;
  note?: string;
}
