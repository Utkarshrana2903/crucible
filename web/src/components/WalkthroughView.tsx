import {
  FolderGit2,
  Radar,
  GitBranch,
  Activity,
  ShieldCheck,
  FileCheck2,
  ArrowRight,
  CheckCircle2,
  Compass,
  BookOpen,
} from "lucide-react";
import type { WorkspaceInfo } from "../types";

export type GuideTargetTab =
  | "workspaces"
  | "discovery"
  | "workflows"
  | "mission"
  | "verify"
  | "reports"
  | "history";

export function WalkthroughView({
  activeWs,
  runCount,
  onNavigate,
}: {
  activeWs: WorkspaceInfo | null;
  runCount: number;
  onNavigate: (tab: GuideTargetTab) => void;
}) {
  const steps: Array<{
    num: string;
    tab: GuideTargetTab;
    title: string;
    subtitle: string;
    icon: any;
    done: boolean;
    cta: string;
    bullets: string[];
  }> = [
    {
      num: "01",
      tab: "workspaces",
      title: "Connect a Repository & Probe Your Server",
      subtitle: "Tell Crucible where your backend code lives and where it is running.",
      icon: FolderGit2,
      done: Boolean(activeWs),
      cta: "Open Workspaces",
      bullets: [
        "Paste a local folder path or clone any public HTTPS GitHub repository into a clean sandbox.",
        "Set the Target Base URL (e.g. http://127.0.0.1:8000) and click Probe Target to confirm /health, /openapi.json, and optional local Ollama status.",
      ],
    },
    {
      num: "02",
      tab: "discovery",
      title: "Discover API Routes & Test Authentication",
      subtitle: "Map endpoints, data-flow dependencies, and verify 1-agent login before scaling.",
      icon: Radar,
      done: Boolean(activeWs?.has_api_graph && activeWs?.has_roles),
      cta: "Open Discovery & Auth",
      bullets: [
        "Click Run Discovery to parse OpenAPI specs and Tree-sitter AST routes into .crucible/api_graph.json.",
        "Pick an auth mode per role (Dynamic Register, Seeded Pool, Static Token, or No-Auth) and click Test Auth to confirm token capture works.",
      ],
    },
    {
      num: "03",
      tab: "workflows",
      title: "Review Workflows & Run a 5-Agent Dry Run",
      subtitle: "Shape single-role or multi-role journeys and catch 4xx payload bugs early.",
      icon: GitBranch,
      done: Boolean(activeWs?.has_workflows),
      cta: "Open Workflow Builder",
      bullets: [
        "Inspect auto-synthesized steps, add preconditions (like a 90/10 delivery/cancel split), or wire cross-role WorldBus events (emits_event -> waits_for_event with partition_by).",
        "Click 5-Agent Dry Run to test the entire flow with 5 actors and surface any HTTP 400/422 payload mismatches inline.",
      ],
    },
    {
      num: "04",
      tab: "mission",
      title: "Launch a Live Simulation in Mission Control",
      subtitle: "Scale to 100-1,000+ stateful actors while streaming live telemetry.",
      icon: Activity,
      done: runCount > 0,
      cta: "Open Mission Control",
      bullets: [
        "Set per-role actor counts, concurrency, RPS cap, deterministic seed, and optional LLM ratio (0% runs fully deterministic with zero GPU load).",
        "Watch real-time RPS, p50/p95 latency, HTTP status splits, WorldBus queue depths, and redacted traces ? or hit Abort Run at any moment.",
      ],
    },
    {
      num: "05",
      tab: "verify",
      title: "Deep-Dive Test Findings, Replay & Regression Diffs",
      subtitle: "Inspect performance headroom, transaction stories, bugs, and exports ? even on green runs.",
      icon: ShieldCheck,
      done: runCount > 0,
      cta: "Open Test Findings",
      bullets: [
        "Overview & Bottlenecks: check latency budget headroom, p99/p50 tail jitter, slowest endpoint outliers, role utilization, and domain outcomes.",
        "Journey & WorldBus: inspect step-by-step workflow funnels, cross-role handoff wait times, partition load bars, and correlated multi-actor transaction timelines.",
        "Bugs, Compare & Export: replay Stage 4 cURL/pytest reproducers, diff p95 regressions against any baseline run, or export JSON, CSV, and Audit PDF.",
      ],
    },
    {
      num: "06",
      tab: "reports",
      title: "Generate, Tamper-Check & Query Audit PDFs",
      subtitle: "Prove every single metric with SHA-256-verified ledgers.",
      icon: FileCheck2,
      done: runCount > 0,
      cta: "Open Reports & Ledger",
      bullets: [
        "Generate Grouped Reports or Full Audit Dossiers and inspect the 12 Canonical + 17 PDF Quality Gate scorecards.",
        "Search the embedded lossless JSON ledger by entity or agent ID, or drag-and-drop any Audit PDF to verify it has not been tampered with.",
      ],
    },
  ];

  const glossary = [
    {
      term: "WorldBus",
      desc: "Crucible's async cross-role event bus. One role emits an event (e.g. customer emits order_placed) and another role consumes it (merchant accepts, rider delivers). Single-role runs don't need it.",
    },
    {
      term: "partition_by",
      desc: "Routes WorldBus events strictly to the actor owning that key (e.g. merchant_id) so independent kitchens or tenants never grab each other's events or trigger artificial HTTP 403 errors.",
    },
    {
      term: "Stage 4 Verification",
      desc: "Automatic post-run audit checking for unhandled 5xx/network faults, auth leaks, p95 latency spikes, idempotency breaks, and custom invariants ? exporting minimal cURL and pytest reproducers.",
    },
    {
      term: "Canonical & PDF Gates (12 + 17)",
      desc: "Reconciliation checks guaranteeing every actor, request count, rating sum, and WorldBus tally in the PDF matches raw traces 1:1, sealed with an embedded SHA-256 ledger digest.",
    },
    {
      term: "Seeded Account Pool",
      desc: "Pre-existing test accounts (like fixed kitchen owners or zone riders) bound to a role in roles.yaml alongside dynamically registered customer accounts.",
    },
    {
      term: "Tail-Latency Jitter (p99/p50)",
      desc: "Ratio between 99th-percentile and median response times. A ratio above 5x flags erratic tail spikes caused by DB locks or pool exhaustion even when average latency looks healthy.",
    },
    {
      term: "Correlated Journey Replay",
      desc: "Reconstructs the complete multi-actor story of a single entity (like one order from customer checkout to kitchen prep to rider delivery) with exact millisecond offsets.",
    },
    {
      term: "LLM Ratio (0% - 100%)",
      desc: "Controls what share of high-level behavioral decisions call an LLM versus fast deterministic policies. Leave at 0% for rapid, repeatable, zero-GPU stress runs.",
    },
  ];

  return (
    <div className="space-y-6">
      {/* Hero */}
      <div className="rounded-lg border border-emerald-500/25 bg-[#15181E] p-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="max-w-3xl">
            <div className="inline-flex items-center gap-1.5 text-[11px] mono-num uppercase tracking-wider text-emerald-400">
              <Compass className="w-3.5 h-3.5" />
              First-Time Walkthrough
            </div>
            <h1 className="text-2xl font-semibold tracking-tight text-white mt-1.5">
              Welcome to the Crucible Control Plane
            </h1>
            <p className="text-sm text-slate-300 leading-relaxed mt-2">
              Crucible discovers your backend&apos;s API automatically, simulates hundreds or thousands of realistic stateful users across multiple roles, catches real race conditions &amp; latency bottlenecks, and seals the proof inside SHA-256-verified Audit PDFs. Follow the 6 steps below ? and hover any{" "}
              <span className="inline-flex items-center px-1.5 py-0.5 rounded bg-white/10 text-emerald-300 mono-num text-xs">i</span>{" "}
              icon anywhere in the app for instant column &amp; field explanations.
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              onClick={() => onNavigate("workspaces")}
              className="inline-flex items-center gap-1.5 rounded-md bg-emerald-500 hover:bg-emerald-400 px-4 py-2 text-xs font-semibold text-[#0A140F] cursor-pointer transition"
            >
              Start Step 01
              <ArrowRight className="w-3.5 h-3.5" />
            </button>
            {activeWs && (
              <button
                onClick={() => onNavigate("mission")}
                className="inline-flex items-center gap-1.5 rounded-md border border-white/15 bg-[#1E222B] hover:bg-[#272C38] px-4 py-2 text-xs font-medium text-white cursor-pointer transition"
              >
                Jump to Mission Control ({activeWs.name})
              </button>
            )}
          </div>
        </div>
      </div>

      {/* 6-Step Guided Journey */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        {steps.map((s) => {
          const Icon = s.icon;
          return (
            <div
              key={s.num}
              className="rounded-lg border border-white/[0.08] bg-[#15181E] p-5 flex flex-col justify-between gap-4 hover:border-white/15 transition"
            >
              <div className="space-y-3">
                <div className="flex items-start justify-between gap-3">
                  <div className="flex items-center gap-3">
                    <div className="w-9 h-9 rounded-md border border-white/10 bg-[#0E1013] flex items-center justify-center shrink-0">
                      <Icon className="w-4 h-4 text-emerald-400" />
                    </div>
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="mono-num text-[11px] text-emerald-400">STEP {s.num}</span>
                        {s.done && (
                          <span className="inline-flex items-center gap-1 text-[10px] mono-num text-emerald-400 bg-emerald-500/10 border border-emerald-500/25 px-1.5 py-0.5 rounded">
                            <CheckCircle2 className="w-3 h-3" /> Ready
                          </span>
                        )}
                      </div>
                      <h2 className="text-sm font-semibold text-white mt-0.5">{s.title}</h2>
                    </div>
                  </div>
                </div>
                <p className="text-xs text-slate-400">{s.subtitle}</p>
                <ul className="space-y-1.5 text-xs text-slate-300 leading-relaxed list-disc pl-4">
                  {s.bullets.map((b, i) => (
                    <li key={i}>{b}</li>
                  ))}
                </ul>
              </div>

              <div className="pt-3 border-t border-white/[0.06] flex justify-end">
                <button
                  onClick={() => onNavigate(s.tab)}
                  className="inline-flex items-center gap-1.5 rounded-md border border-white/10 bg-[#1E222B] hover:bg-[#272C38] px-3 py-1.5 text-xs font-medium text-white cursor-pointer transition"
                >
                  {s.cta}
                  <ArrowRight className="w-3.5 h-3.5 text-emerald-400" />
                </button>
              </div>
            </div>
          );
        })}
      </div>

      {/* Key Concepts Glossary */}
      <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-5 space-y-4">
        <div className="flex items-center gap-2 text-sm font-semibold text-white">
          <BookOpen className="w-4 h-4 text-emerald-400" />
          Key Crucible Concepts (Plain English)
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-3">
          {glossary.map((g) => (
            <div key={g.term} className="rounded-md border border-white/[0.06] bg-[#0E1013] p-3.5">
              <div className="mono-num text-xs font-semibold text-emerald-400">{g.term}</div>
              <p className="text-xs text-slate-300 leading-relaxed mt-1.5">{g.desc}</p>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
