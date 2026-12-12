import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { useNavigate } from "react-router";
import { toast } from "sonner";
import { api } from "@/lib/api";
import { useCurrentProject } from "@/lib/currentProject";
import { useMeta } from "@/lib/queries";
import { Button } from "@/components/ui/Button";
import { Dialog, DialogContent } from "@/components/ui/Dialog";
import { Field, Input, Segmented, Select, Textarea } from "@/components/ui/Form";
import { Skeleton } from "@/components/ui/Skeleton";

/** Creates a real video at Research and (by default) sends it to Gate 1: Topic Approval. */
export function NewVideoDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const { data: meta, isLoading } = useMeta();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { setProjectId } = useCurrentProject();
  const [title, setTitle] = useState("");
  const [category, setCategory] = useState("AI");
  const [format, setFormat] = useState("Shorts (30-60s)");
  const [language, setLanguage] = useState("");
  const [audience, setAudience] = useState("");
  const [notes, setNotes] = useState("");
  const [submit, setSubmit] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    if (meta && !language) setLanguage(meta.default_language);
    if (meta && !audience) setAudience(meta.default_audience);
  }, [meta]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!open) {
      setTitle("");
      setNotes("");
      setError("");
    }
  }, [open]);

  const create = useMutation({
    mutationFn: api.createProject,
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: ["projects"] });
      qc.invalidateQueries({ queryKey: ["overview"] });
      setProjectId(res.project.id);
      toast.success(`Video #${res.project.id} created`, { description: res.message });
      onOpenChange(false);
      navigate(`/library?video=${res.project.id}`);
    },
    onError: (e: Error) => setError(e.message),
  });

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (title.trim().length < 3) {
      setError("Give the video a clear topic (at least 3 characters).");
      return;
    }
    setError("");
    create.mutate({ title: title.trim(), category, format, language, audience, notes, submit_for_approval: submit });
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        title="New video"
        description="Describe the topic. After you approve it (Gate 1), the script, voice, visuals, video, thumbnail and SEO are made automatically."
      >
        {isLoading || !meta ? (
          <div className="space-y-3">
            <Skeleton className="h-10" />
            <Skeleton className="h-10" />
            <Skeleton className="h-24" />
          </div>
        ) : (
          <form onSubmit={onSubmit} className="space-y-4">
            <Field label="Topic" htmlFor="nv-title" hint="Specific and searchable works best, e.g. “5 free AI tools that save students 2 hours a day”." error={error || undefined}>
              <Input id="nv-title" value={title} onChange={(e) => setTitle(e.target.value)} placeholder="What is this video about?" autoFocus maxLength={200} />
            </Field>
            <Field label="Format">
              <Segmented
                name="nv-format"
                value={format}
                onChange={setFormat}
                options={meta.formats.map((f) => ({
                  value: f.key,
                  label: (
                    <span className="flex flex-col items-center leading-tight">
                      <span>{f.label}</span>
                      <span className="text-[10px] text-faint">{f.hint}</span>
                    </span>
                  ),
                }))}
              />
            </Field>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Category" htmlFor="nv-cat">
                <Select id="nv-cat" value={category} onChange={(e) => setCategory(e.target.value)}>
                  {meta.categories.map((c) => (
                    <option key={c}>{c}</option>
                  ))}
                </Select>
              </Field>
              <Field label="Language" htmlFor="nv-lang">
                <Select id="nv-lang" value={language} onChange={(e) => setLanguage(e.target.value)}>
                  {meta.languages.map((l) => (
                    <option key={l.key} value={l.key}>
                      {l.label}
                    </option>
                  ))}
                </Select>
              </Field>
            </div>
            <Field label="Audience" htmlFor="nv-aud">
              <Input id="nv-aud" value={audience} onChange={(e) => setAudience(e.target.value)} maxLength={200} />
            </Field>
            <Field label="Notes for the AI (optional)" htmlFor="nv-notes">
              <Textarea id="nv-notes" value={notes} onChange={(e) => setNotes(e.target.value)} maxLength={2000} placeholder="Angle, points to cover, things to avoid…" />
            </Field>
            <label className="flex cursor-pointer items-start gap-2.5 rounded-md border border-border bg-bg-subtle p-3 text-sm">
              <input type="checkbox" checked={submit} onChange={(e) => setSubmit(e.target.checked)} className="mt-0.5 h-4 w-4 accent-[hsl(var(--accent))]" />
              <span>
                <span className="text-text">Send for Topic Approval now</span>
                <span className="block text-xs text-muted">It appears in Approval Center as Gate 1. Nothing is produced until you approve it.</span>
              </span>
            </label>
            <div className="flex justify-end gap-2 pt-1">
              <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
                Cancel
              </Button>
              <Button type="submit" variant="primary" loading={create.isPending}>
                Create video
              </Button>
            </div>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
