import { ArrowLeft, ExternalLink, Hammer } from "lucide-react";
import { Link, useLocation } from "react-router";
import { findNav } from "@/lib/nav";
import { useMeta } from "@/lib/queries";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { PageHeader } from "@/components/ui/PageHeader";

const PHASE_NOTES: Record<string, string> = {
  F2: "next",
  F3: "after Topic Research and Approval Center",
  F4: "soon",
  F5: "soon",
  F6: "next",
};

/** Shown for pages whose React version isn't built yet. Points to the working page in the classic studio. */
export default function ClassicPage() {
  const { pathname } = useLocation();
  const nav = findNav(pathname);
  const { data: meta } = useMeta();
  const classicUrl = meta?.classic_studio_url || "http://localhost:8501";
  if (!nav) return null;
  return (
    <div>
      <PageHeader title={nav.label} description={nav.description} />
      <Card className="mx-auto max-w-2xl p-8 text-center">
        <div className="mx-auto mb-4 grid h-12 w-12 place-items-center rounded-full border border-border bg-surface-2 text-accent">
          <Hammer className="h-5 w-5" aria-hidden />
        </div>
        <h2 className="text-lg font-semibold">This page is being rebuilt</h2>
        <p className="mx-auto mt-2 max-w-md text-sm text-muted">
          The new {nav.label} arrives {PHASE_NOTES[nav.phase || ""] || "soon"}. Until then, everything on it works in the classic
          studio, which uses the same videos and settings.
        </p>
        <div className="mt-6 flex flex-wrap justify-center gap-2">
          <a href={classicUrl} target="_blank" rel="noopener noreferrer">
            <Button variant="primary">
              Open {nav.classic || nav.label} in classic studio <ExternalLink className="h-4 w-4" aria-hidden />
            </Button>
          </a>
          <Link to="/">
            <Button variant="ghost">
              <ArrowLeft className="h-4 w-4" aria-hidden /> Back to Overview
            </Button>
          </Link>
        </div>
        <p className="mt-5 text-xs text-faint">
          In the classic studio, choose “{nav.classic || nav.label}” in the left sidebar. If it doesn't open, start it with: streamlit run app.py
        </p>
      </Card>
    </div>
  );
}
