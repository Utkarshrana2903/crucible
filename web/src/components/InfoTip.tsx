import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Info } from "lucide-react";

export function InfoTip({ text, className = "" }: { text: string; className?: string }) {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ top: number; left: number; below: boolean }>({
    top: 0,
    left: 0,
    below: false,
  });
  const btnRef = useRef<HTMLButtonElement | null>(null);

  function updatePosition() {
    const el = btnRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const tooltipW = 264;
    const below = rect.top < 110;
    const rawLeft = rect.left + rect.width / 2 - tooltipW / 2;
    const clampedLeft = Math.max(12, Math.min(window.innerWidth - tooltipW - 12, rawLeft));
    setPos({
      top: below ? rect.bottom + 8 : rect.top - 8,
      left: clampedLeft,
      below,
    });
  }

  useEffect(() => {
    if (!open) return;
    updatePosition();
    const close = () => setOpen(false);
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [open]);

  return (
    <span className={`inline-flex items-center align-middle ${className}`}>
      <button
        ref={btnRef}
        type="button"
        aria-label={text}
        onMouseEnter={() => {
          updatePosition();
          setOpen(true);
        }}
        onMouseLeave={() => setOpen(false)}
        onFocus={() => {
          updatePosition();
          setOpen(true);
        }}
        onBlur={() => setOpen(false)}
        onClick={(e) => {
          e.stopPropagation();
          updatePosition();
          setOpen((v) => !v);
        }}
        className="inline-flex items-center justify-center rounded-full text-slate-500 hover:text-emerald-400 focus:text-emerald-400 focus:outline-none transition cursor-help p-0.5"
      >
        <Info className="w-3.5 h-3.5" />
      </button>

      {open &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            role="tooltip"
            style={{
              position: "fixed",
              top: pos.top,
              left: pos.left,
              width: 264,
              transform: pos.below ? "translateY(0)" : "translateY(-100%)",
              zIndex: 9999,
            }}
            className="pointer-events-none rounded-md border border-white/15 bg-[#1B202A] px-3 py-2 text-[12px] leading-relaxed font-normal normal-case tracking-normal text-slate-200 shadow-2xl"
          >
            {text}
          </div>,
          document.body
        )}
    </span>
  );
}

export function ColHead({
  label,
  tip,
  align = "left",
}: {
  label: string;
  tip: string;
  align?: "left" | "right";
}) {
  return (
    <span className={`inline-flex items-center gap-1 ${align === "right" ? "justify-end" : "justify-start"}`}>
      <span>{label}</span>
      <InfoTip text={tip} />
    </span>
  );
}
