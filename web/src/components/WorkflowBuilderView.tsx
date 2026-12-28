import { useEffect, useState } from "react";
import {
  GitBranch,
  Save,
  RefreshCw,
  Play,
  Plus,
  Trash2,
  ArrowUp,
  ArrowDown,
  Radio,
  CheckCircle2,
  AlertTriangle,
} from "lucide-react";
import type { WorkspaceInfo } from "../types";
import { api } from "../api";
import { InfoTip } from "./InfoTip";

export function WorkflowBuilderView({
  workspace,
  onWorkspaceMutated,
}: {
  workspace: WorkspaceInfo | null;
  onWorkspaceMutated: () => Promise<void>;
}) {
  const [wfDoc, setWfDoc] = useState<Record<string, any> | null>(null);
  const [actionsList, setActionsList] = useState<string[]>([]);
  const [rolesList, setRolesList] = useState<string[]>([]);
  const [selectedWfIdx, setSelectedWfIdx] = useState(0);
  const [saving, setSaving] = useState(false);
  const [resynthing, setResynthing] = useState(false);
  const [dryRunning, setDryRunning] = useState(false);
  const [dryResult, setDryResult] = useState<Record<string, any> | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function loadAll(wsId: string) {
    setError(null);
    const [w, r] = await Promise.all([api.getWorkflows(wsId), api.getRoles(wsId)]);
    setWfDoc(w);
    setRolesList((r.roles || []).map((x: any) => String(x.name)));
    setActionsList((r.actions || []).map((x: any) => String(x.action_id)));
    setSelectedWfIdx(0);
    setDryResult(null);
  }

  useEffect(() => {
    if (!workspace) {
      setWfDoc(null);
      return;
    }
    loadAll(workspace.id).catch((err) => setError(err instanceof Error ? err.message : String(err)));
  }, [workspace?.id]);

  const workflows: Array<Record<string, any>> = wfDoc?.workflows || [];
  const activeWf = workflows[selectedWfIdx] || null;
  const steps: Array<Record<string, any>> = activeWf?.steps || [];

  function mutateActiveWf(patch: Record<string, any>) {
    if (!wfDoc || !activeWf) return;
    const next = workflows.map((w, i) => (i === selectedWfIdx ? { ...w, ...patch } : w));
    setWfDoc({ ...wfDoc, workflows: next });
    setNotice(null);
  }

  function mutateStep(idx: number, patch: Record<string, any>) {
    const nextSteps = steps.map((s, i) => (i === idx ? { ...s, ...patch } : s));
    mutateActiveWf({ steps: nextSteps });
  }

  function moveStep(idx: number, delta: number) {
    const target = idx + delta;
    if (target < 0 || target >= steps.length) return;
    const copy = [...steps];
    const [item] = copy.splice(idx, 1);
    copy.splice(target, 0, item);
    mutateActiveWf({ steps: copy });
  }

  function addStep() {
    const nextStep = {
      step_id: `step_${steps.length + 1}`,
      role: rolesList[0] || "user",
      action: actionsList[0] || "list_items",
      preconditions: [],
      waits_for_event: null,
      emits_event: null,
      partition_by: null,
      expected_statuses: [200],
      on_failure: "abort",
      max_retries: 0,
      body_override: null,
    };
    mutateActiveWf({ steps: [...steps, nextStep] });
  }

  async function handleSave() {
    if (!workspace || !wfDoc) return;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const saved = await api.saveWorkflows(workspace.id, wfDoc);
      setWfDoc(saved);
      await onWorkspaceMutated();
      setNotice("Saved .crucible/workflows.yaml cleanly.");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  async function handleResynthesize() {
    if (!workspace) return;
    setResynthing(true);
    setError(null);
    try {
      const regenerated = await api.resynthesizeWorkflows(workspace.id);
      setWfDoc(regenerated);
      setSelectedWfIdx(0);
      await onWorkspaceMutated();
      setNotice("Re-synthesized default workflows from api_graph.json + roles.yaml.");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setResynthing(false);
    }
  }

  async function handleDryRun() {
    if (!workspace) return;
    setDryRunning(true);
    setError(null);
    setDryResult(null);
    try {
      const res = await api.dryRunWorkflow(workspace.id, {
        target_url: workspace.target_url,
        workflow_id: activeWf?.id || null,
        primary_count: 5,
      });
      setDryResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setDryRunning(false);
    }
  }

  if (!workspace) {
    return (
      <div className="rounded-lg border border-dashed border-white/10 p-12 text-center text-xs text-slate-500">
        Select a workspace first to view or edit workflows.
      </div>
    );
  }

  const handoffs: Array<{ from: string; event: string; partition: string | null; to: string }> = [];
  for (const st of steps) {
    if (st.emits_event) {
      const consumers = steps.filter((c) => c.waits_for_event === st.emits_event);
      if (consumers.length > 0) {
        for (const c of consumers) {
          handoffs.push({
            from: `${st.role}:${st.step_id}`,
            event: st.emits_event,
            partition: st.partition_by || c.partition_by || null,
            to: `${c.role}:${c.step_id}`,
          });
        }
      } else {
        handoffs.push({ from: `${st.role}:${st.step_id}`, event: st.emits_event, partition: st.partition_by || null, to: "(unconsumed)" });
      }
    }
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-white">Workflow &amp; WorldBus Builder</h1>
          <p className="text-xs text-slate-400 mt-1">
            Compose single-role or cross-role journeys, wire partitioned WorldBus handoffs, and run a 5-Agent Dry Run before scaling.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={handleResynthesize}
            disabled={resynthing}
            className="inline-flex items-center gap-1.5 rounded-md border border-white/10 bg-[#1E222B] hover:bg-[#272C38] px-3 py-2 text-xs text-slate-200 cursor-pointer disabled:opacity-40"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${resynthing ? "animate-spin" : ""}`} />
            Auto-Synthesize
          </button>
          <button
            onClick={handleDryRun}
            disabled={dryRunning || !activeWf}
            className="inline-flex items-center gap-1.5 rounded-md border border-amber-500/35 bg-amber-500/15 hover:bg-amber-500/25 px-3 py-2 text-xs font-medium text-amber-300 cursor-pointer disabled:opacity-40"
          >
            <Play className="w-3.5 h-3.5 fill-current" />
            {dryRunning ? "Running 5-Agent Dry Run..." : "5-Agent Dry Run"}
          </button>
          <button
            onClick={handleSave}
            disabled={saving || !wfDoc}
            className="inline-flex items-center gap-1.5 rounded-md bg-emerald-500 hover:bg-emerald-400 disabled:opacity-40 px-3.5 py-2 text-xs font-semibold text-[#0A140F] cursor-pointer"
          >
            <Save className="w-3.5 h-3.5" />
            {saving ? "Saving..." : "Save workflows.yaml"}
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-rose-500/30 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-300">{error}</div>
      )}
      {notice && (
        <div className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-300">{notice}</div>
      )}

      {dryResult && (
        <div
          className={`rounded-lg border p-4 space-y-3 ${
            dryResult.passed ? "border-emerald-500/35 bg-emerald-500/10" : "border-amber-500/35 bg-amber-500/10"
          }`}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="flex items-center gap-2 text-xs font-semibold">
              {dryResult.passed ? (
                <>
                  <CheckCircle2 className="w-4 h-4 text-emerald-400" />
                  <span className="text-emerald-300">5-AGENT DRY RUN PASSED</span>
                </>
              ) : (
                <>
                  <AlertTriangle className="w-4 h-4 text-amber-400" />
                  <span className="text-amber-200">DRY RUN DETECTED FAILURES</span>
                </>
              )}
            </span>
            <span className="mono-num text-[11px] text-slate-300">
              {dryResult.workflows_completed}/{dryResult.workflows_started} workflows &middot; {dryResult.total_requests} reqs &middot; {dryResult.elapsed_ms}ms
            </span>
          </div>

          {Array.isArray(dryResult.http_failures) && dryResult.http_failures.length > 0 && (
            <div className="space-y-1.5 max-h-[180px] overflow-y-auto mono-num text-[11px]">
              {dryResult.http_failures.map((f: any, idx: number) => (
                <div key={idx} className="rounded border border-rose-500/25 bg-[#0E1013] p-2">
                  <div className="flex items-center justify-between">
                    <span className="text-rose-400">HTTP {f.status_code ?? "ERR"} &middot; {f.endpoint_id}</span>
                    <span className="text-slate-500">{f.agent_id}</span>
                  </div>
                  {f.response_body && <div className="text-[10px] text-slate-400 mt-1 break-all">{f.response_body}</div>}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        {workflows.map((wf, i) => (
          <button
            key={`${wf.id}-${i}`}
            onClick={() => setSelectedWfIdx(i)}
            className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md border text-xs mono-num cursor-pointer ${
              i === selectedWfIdx
                ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-400"
                : "border-white/10 bg-[#15181E] text-slate-400 hover:text-slate-200"
            }`}
          >
            <GitBranch className="w-3 h-3" />
            {wf.id} ({(wf.steps || []).length})
          </button>
        ))}
        <button
          onClick={() => {
            if (!wfDoc) return;
            const next = [
              ...workflows,
              {
                id: `workflow_${workflows.length + 1}`,
                name: `Workflow ${workflows.length + 1}`,
                description: "",
                roles: rolesList.length ? [rolesList[0]] : ["user"],
                approved: true,
                steps: [],
              },
            ];
            setWfDoc({ ...wfDoc, workflows: next });
            setSelectedWfIdx(next.length - 1);
          }}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md border border-dashed border-white/15 text-xs text-slate-400 hover:text-white cursor-pointer"
        >
          <Plus className="w-3 h-3" /> New Workflow
        </button>
      </div>

      {handoffs.length > 0 && (
        <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-4">
          <div className="flex items-center gap-1.5 text-[11px] uppercase tracking-wider text-slate-400 mb-2.5">
            <Radio className="w-3.5 h-3.5 text-emerald-400" />
            WorldBus Cross-Role Handoffs
            <InfoTip text="Visual summary of every async event emitted by one role and consumed by another. Bracketed keys show partition_by ownership routing." />
          </div>
          <div className="flex flex-wrap gap-2 mono-num text-xs">
            {handoffs.map((h, i) => (
              <div key={i} className="inline-flex items-center gap-2 rounded border border-white/10 bg-[#0E1013] px-3 py-1.5">
                <span className="text-slate-200">{h.from}</span>
                <span className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-400 text-[11px]">
                  {h.event}{h.partition ? ` [${h.partition}]` : ""}
                </span>
                <span className="text-slate-500">&rarr;</span>
                <span className="text-slate-200">{h.to}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {activeWf && (
        <div className="rounded-lg border border-white/[0.08] bg-[#15181E] p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-white/[0.06]">
            <div className="flex flex-wrap items-center gap-3">
              <input
                type="text"
                value={activeWf.name || ""}
                onChange={(e) => mutateActiveWf({ name: e.target.value })}
                className="rounded border border-white/10 bg-[#0E1013] px-3 py-1.5 text-sm font-semibold text-white focus:outline-none"
              />
              <label className="flex items-center gap-1.5 text-xs text-slate-300 cursor-pointer">
                <input
                  type="checkbox"
                  checked={Boolean(activeWf.approved)}
                  onChange={(e) => mutateActiveWf({ approved: e.target.checked })}
                  className="accent-emerald-500"
                />
                Approved
                <InfoTip text="Only approved workflows execute automatically during `crucible simulate` unless a specific workflow ID is chosen." />
              </label>
            </div>
            <button
              onClick={addStep}
              className="inline-flex items-center gap-1 rounded border border-white/10 bg-[#1E222B] hover:bg-[#272C38] px-3 py-1.5 text-xs text-slate-200 cursor-pointer"
            >
              <Plus className="w-3.5 h-3.5" /> Add Step
            </button>
          </div>

          <div className="space-y-3">
            {steps.map((st, idx) => {
              const bodyJson = st.body_override ? JSON.stringify(st.body_override) : "";
              const preconds = Array.isArray(st.preconditions) ? st.preconditions.join("; ") : "";
              return (
                <div key={`${st.step_id}-${idx}`} className="rounded-md border border-white/[0.08] bg-[#0E1013] p-4 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2 mono-num text-xs">
                      <span className="text-slate-500">#{idx + 1}</span>
                      <input
                        type="text"
                        value={st.step_id || ""}
                        onChange={(e) => mutateStep(idx, { step_id: e.target.value })}
                        className="rounded border border-white/10 bg-[#15181E] px-2.5 py-1.5 text-white w-48 focus:outline-none"
                      />
                    </div>
                    <div className="flex items-center gap-1">
                      <button onClick={() => moveStep(idx, -1)} className="p-1 text-slate-400 hover:text-white cursor-pointer" title="Move up">
                        <ArrowUp className="w-3.5 h-3.5" />
                      </button>
                      <button onClick={() => moveStep(idx, 1)} className="p-1 text-slate-400 hover:text-white cursor-pointer" title="Move down">
                        <ArrowDown className="w-3.5 h-3.5" />
                      </button>
                      <button
                        onClick={() => mutateActiveWf({ steps: steps.filter((_, i) => i !== idx) })}
                        className="p-1 text-slate-500 hover:text-rose-400 cursor-pointer"
                        title="Remove step"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>

                  <div className="grid grid-cols-2 lg:grid-cols-6 gap-2.5 text-xs mono-num">
                    <div>
                      <label className="flex items-center gap-1 text-[10px] uppercase text-slate-400 mb-1">
                        Role
                        <InfoTip text="Actor role executing this step (must match a role defined in roles.yaml)." />
                      </label>
                      <input
                        type="text"
                        list="crucible-roles-list"
                        value={st.role || ""}
                        onChange={(e) => mutateStep(idx, { role: e.target.value })}
                        className="w-full rounded border border-white/10 bg-[#15181E] px-2.5 py-1.5 text-slate-200"
                      />
                    </div>
                    <div>
                      <label className="flex items-center gap-1 text-[10px] uppercase text-slate-400 mb-1">
                        Action
                        <InfoTip text="Action ID mapped to an API endpoint in roles.yaml (e.g. create_order, transition_order)." />
                      </label>
                      <input
                        type="text"
                        list="crucible-actions-list"
                        value={st.action || ""}
                        onChange={(e) => mutateStep(idx, { action: e.target.value })}
                        className="w-full rounded border border-white/10 bg-[#15181E] px-2.5 py-1.5 text-slate-200"
                      />
                    </div>
                    <div>
                      <label className="flex items-center gap-1 text-[10px] uppercase text-slate-400 mb-1">
                        Waits For
                        <InfoTip text="WorldBus event name this role blocks on before executing (e.g. order_placed)." />
                      </label>
                      <input
                        type="text"
                        value={st.waits_for_event || ""}
                        onChange={(e) => mutateStep(idx, { waits_for_event: e.target.value || null })}
                        placeholder="order_placed"
                        className="w-full rounded border border-white/10 bg-[#15181E] px-2.5 py-1.5 text-emerald-300 placeholder:text-slate-600"
                      />
                    </div>
                    <div>
                      <label className="flex items-center gap-1 text-[10px] uppercase text-slate-400 mb-1">
                        Emits Event
                        <InfoTip text="WorldBus event published when this step succeeds, carrying extracted IDs to downstream roles." />
                      </label>
                      <input
                        type="text"
                        value={st.emits_event || ""}
                        onChange={(e) => mutateStep(idx, { emits_event: e.target.value || null })}
                        placeholder="order_ready"
                        className="w-full rounded border border-white/10 bg-[#15181E] px-2.5 py-1.5 text-emerald-300 placeholder:text-slate-600"
                      />
                    </div>
                    <div>
                      <label className="flex items-center gap-1 text-[10px] uppercase text-slate-400 mb-1">
                        Partition By
                        <InfoTip text="Memory key (e.g. merchant_id) that isolates WorldBus queues per owner so consumers only receive their own events." />
                      </label>
                      <input
                        type="text"
                        value={st.partition_by || ""}
                        onChange={(e) => mutateStep(idx, { partition_by: e.target.value || null })}
                        placeholder="merchant_id"
                        className="w-full rounded border border-white/10 bg-[#15181E] px-2.5 py-1.5 text-amber-300 placeholder:text-slate-600"
                      />
                    </div>
                    <div>
                      <label className="flex items-center gap-1 text-[10px] uppercase text-slate-400 mb-1">
                        On Failure
                        <InfoTip text="How to handle unexpected HTTP errors: abort stops the actor's workflow; skip continues; retry replays up to max_retries." />
                      </label>
                      <select
                        value={st.on_failure || "abort"}
                        onChange={(e) => mutateStep(idx, { on_failure: e.target.value })}
                        className="w-full rounded border border-white/10 bg-[#15181E] px-2.5 py-1.5 text-sm text-slate-200"
                      >
                        <option value="abort">abort</option>
                        <option value="skip">skip</option>
                        <option value="retry">retry</option>
                      </select>
                    </div>
                  </div>

                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-2.5 text-xs mono-num">
                    <div>
                      <label className="flex items-center gap-1 text-[10px] uppercase text-slate-400 mb-1">
                        Preconditions (semicolon-separated)
                        <InfoTip text="AST-sandboxed expressions deciding whether this step runs (e.g. actor['index'] % 10 == 0 for a 10% cancel branch)." />
                      </label>
                      <input
                        type="text"
                        value={preconds}
                        onChange={(e) => {
                          const parts = e.target.value
                            .split(";")
                            .map((s) => s.trim())
                            .filter(Boolean);
                          mutateStep(idx, { preconditions: parts });
                        }}
                        placeholder="actor['index'] % 10 != 0"
                        className="w-full rounded border border-white/10 bg-[#15181E] px-2.5 py-1.5 text-slate-300 placeholder:text-slate-600"
                      />
                    </div>
                    <div>
                      <label className="flex items-center gap-1 text-[10px] uppercase text-slate-400 mb-1">
                        Body Override (JSON)
                        <InfoTip text="Static JSON fields merged into the request payload for this step (e.g. {'to_status': 'ACCEPTED'})." />
                      </label>
                      <input
                        type="text"
                        defaultValue={bodyJson}
                        onBlur={(e) => {
                          const raw = e.target.value.trim();
                          if (!raw) {
                            mutateStep(idx, { body_override: null });
                            return;
                          }
                          try {
                            mutateStep(idx, { body_override: JSON.parse(raw) });
                            setError(null);
                          } catch {
                            setError(`Invalid JSON in body_override for step ${st.step_id}`);
                          }
                        }}
                        placeholder='{"to_status": "ACCEPTED"}'
                        className="w-full rounded border border-white/10 bg-[#15181E] px-2.5 py-1.5 text-slate-300 placeholder:text-slate-600"
                      />
                    </div>
                  </div>
                </div>
              );
            })}
            {steps.length === 0 && (
              <div className="py-8 text-center text-xs text-slate-500">No steps yet. Click Add Step or Auto-Synthesize.</div>
            )}
          </div>

          <datalist id="crucible-roles-list">
            {rolesList.map((r) => (
              <option key={r} value={r} />
            ))}
          </datalist>
          <datalist id="crucible-actions-list">
            {actionsList.map((a) => (
              <option key={a} value={a} />
            ))}
          </datalist>
        </div>
      )}
    </div>
  );
}
