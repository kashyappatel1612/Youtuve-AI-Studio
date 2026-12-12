import { Link } from "react-router";

export function Logo({ compact = false }: { compact?: boolean }) {
  return (
    <Link to="/" className="flex items-center gap-2.5" aria-label="YouTube AI Studio home">
      <span className="grid h-8 w-8 shrink-0 place-items-center rounded-[9px] bg-gradient-to-br from-accent to-accent-2 shadow-[0_6px_20px_-6px_hsl(var(--accent))]">
        <svg viewBox="0 0 24 24" className="h-3.5 w-3.5 translate-x-px fill-white" aria-hidden>
          <path d="M7 4.5v15l12-7.5z" />
        </svg>
      </span>
      {!compact && (
        <span className="leading-tight">
          <span className="block text-sm font-semibold text-text">AI Studio</span>
          <span className="block text-[11px] text-faint">YouTube automation</span>
        </span>
      )}
    </Link>
  );
}
