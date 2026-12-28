import type { SeriesPoint } from "../types";

export function LiveChart({ series }: { series: SeriesPoint[] }) {
  const width = 680;
  const height = 210;
  const padL = 48;
  const padR = 52;
  const padT = 18;
  const padB = 28;
  const innerW = width - padL - padR;
  const innerH = height - padT - padB;

  if (series.length === 0) {
    return (
      <div className="h-[210px] flex flex-col items-center justify-center rounded-md border border-dashed border-white/10 text-xs text-slate-500">
        <span className="mono-num">AWAITING LIVE STREAM</span>
        <span className="mt-1 text-[11px] text-slate-600">Launch a simulation to stream 250 ms RPS &amp; latency telemetry</span>
      </div>
    );
  }

  const pts = series.length === 1 ? [{ ...series[0], t: 0 }, series[0]] : series;
  const maxRps = Math.max(5, ...pts.map((p) => p.rps)) * 1.15;
  const maxLat = Math.max(50, ...pts.map((p) => p.p95_ms)) * 1.15;
  const tMin = pts[0].t;
  const tMax = Math.max(tMin + 1, pts[pts.length - 1].t);

  const xOf = (t: number) => padL + ((t - tMin) / (tMax - tMin)) * innerW;
  const yRps = (v: number) => padT + innerH - (v / maxRps) * innerH;
  const yLat = (v: number) => padT + innerH - (v / maxLat) * innerH;

  const rpsPath = pts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p.t).toFixed(1)},${yRps(p.rps).toFixed(1)}`).join(" ");
  const rpsArea = `${rpsPath} L${xOf(pts[pts.length - 1].t).toFixed(1)},${padT + innerH} L${xOf(pts[0].t).toFixed(1)},${padT + innerH} Z`;
  const p95Path = pts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p.t).toFixed(1)},${yLat(p.p95_ms).toFixed(1)}`).join(" ");
  const p50Path = pts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p.t).toFixed(1)},${yLat(p.p50_ms).toFixed(1)}`).join(" ");

  const yTicks = [0, 0.33, 0.66, 1];

  return (
    <div className="w-full overflow-hidden">
      <div className="mb-2 flex items-center justify-between text-[11px] text-slate-400">
        <div className="flex items-center gap-4">
          <span className="flex items-center gap-1.5">
            <span className="inline-block h-2 w-2 rounded-full bg-emerald-400" />
            RPS (left)
          </span>
          <span className="flex items-center gap-1.5">
            <span className="inline-block h-2 w-2 rounded-full bg-amber-400" />
            p95 ms (right)
          </span>
          <span className="flex items-center gap-1.5">
            <span className="inline-block h-2 w-2 rounded-full bg-slate-300" />
            p50 ms (right)
          </span>
        </div>
        <span className="mono-num text-slate-500">window: {(tMax - tMin).toFixed(1)}s</span>
      </div>
      <svg viewBox={`0 0 ${width} ${height}`} className="w-full h-[210px] block">
        <defs>
          <linearGradient id="rpsFill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#10B981" stopOpacity="0.22" />
            <stop offset="100%" stopColor="#10B981" stopOpacity="0.01" />
          </linearGradient>
        </defs>
        {yTicks.map((t) => {
          const y = padT + innerH - t * innerH;
          return (
            <g key={t}>
              <line x1={padL} x2={width - padR} y1={y} y2={y} stroke="rgba(255,255,255,0.06)" strokeWidth="1" />
              <text x={padL - 8} y={y + 3} textAnchor="end" fill="#64748B" fontSize="10" className="mono-num">
                {(t * maxRps).toFixed(0)}
              </text>
              <text x={width - padR + 8} y={y + 3} textAnchor="start" fill="#64748B" fontSize="10" className="mono-num">
                {(t * maxLat).toFixed(0)}
              </text>
            </g>
          );
        })}
        <path d={rpsArea} fill="url(#rpsFill)" />
        <path d={rpsPath} fill="none" stroke="#10B981" strokeWidth="2" />
        <path d={p95Path} fill="none" stroke="#F59E0B" strokeWidth="1.6" strokeDasharray="4 2" />
        <path d={p50Path} fill="none" stroke="#CBD5E1" strokeWidth="1.4" />
        <text x={padL} y={height - 6} fill="#64748B" fontSize="10" className="mono-num">
          {tMin.toFixed(1)}s
        </text>
        <text x={width - padR} y={height - 6} textAnchor="end" fill="#64748B" fontSize="10" className="mono-num">
          {tMax.toFixed(1)}s
        </text>
      </svg>
    </div>
  );
}

export function StatusBar({
  s2,
  s3,
  s4,
  s5,
  err,
}: {
  s2: number;
  s3: number;
  s4: number;
  s5: number;
  err: number;
}) {
  const total = Math.max(1, s2 + s3 + s4 + s5 + err);
  const segs = [
    { label: "2xx", count: s2, color: "bg-emerald-500", text: "text-emerald-400" },
    { label: "3xx", count: s3, color: "bg-slate-400", text: "text-slate-300" },
    { label: "4xx", count: s4, color: "bg-amber-500", text: "text-amber-400" },
    { label: "5xx", count: s5, color: "bg-rose-500", text: "text-rose-400" },
    { label: "NET", count: err, color: "bg-rose-700", text: "text-rose-400" },
  ];
  const hasAny = s2 + s3 + s4 + s5 + err > 0;
  return (
    <div>
      <div className="h-2.5 w-full rounded bg-white/5 overflow-hidden flex">
        {hasAny &&
          segs.map(
            (s) =>
              s.count > 0 && (
                <div
                  key={s.label}
                  className={`${s.color} h-full transition-all duration-300`}
                  style={{ width: `${(s.count / total) * 100}%` }}
                  title={`${s.label}: ${s.count}`}
                />
              )
          )}
      </div>
      <div className="mt-3 grid grid-cols-5 gap-2">
        {segs.map((s) => (
          <div key={s.label} className="rounded border border-white/[0.06] bg-[#15181E] px-2.5 py-2">
            <div className="text-[10px] uppercase tracking-wider text-slate-500">{s.label}</div>
            <div className={`mono-num text-sm font-medium mt-0.5 ${s.count > 0 ? s.text : "text-slate-500"}`}>
              {s.count.toLocaleString()}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
