import { useCallback, useEffect, useState } from "react";
import { AlertCircle, CheckCircle2 } from "lucide-react";
import { cn } from "../../lib/utils";

/** A pop-up shown INSIDE a card (the login / sign-up / reset forms), over its top edge. */
export interface Notice {
  kind: "error" | "success";
  title: string;
  lines?: string[];
  action?: { label: string; onClick: () => void };
}

const DURATION_MS = 2000;

/** const notice = useCardNotice(); notice.show({ kind: "error", title: "..." }); <CardNotice {...notice} /> */
export function useCardNotice() {
  const [current, setCurrent] = useState<(Notice & { id: number }) | null>(null);
  const [paused, setPaused] = useState(false); // hovering keeps it open, like any pop-up

  useEffect(() => {
    if (!current || paused) return;
    const timer = setTimeout(() => setCurrent(null), DURATION_MS);
    return () => clearTimeout(timer);
  }, [current, paused]);

  const show = useCallback((n: Notice) => setCurrent({ ...n, id: Date.now() }), []);
  const hide = useCallback(() => setCurrent(null), []);
  return { current, show, hide, setPaused };
}

export function CardNotice({ current, hide, setPaused }: ReturnType<typeof useCardNotice>) {
  if (!current) return null;
  const error = current.kind === "error";
  const Icon = error ? AlertCircle : CheckCircle2;
  // One short line: "Title: message", or for several problems the first one and a count.
  const lines = current.lines ?? [];
  const text = lines.length > 1
    ? `${lines[0]} (+${lines.length - 1} more)`
    : lines.length === 1 ? `${current.title.replace(/[.:]$/, "")}: ${lines[0]}` : current.title;
  return (
    <div
      key={current.id}
      role={error ? "alert" : "status"}
      data-card-notice={current.kind}
      title={[current.title, ...lines].join(" · ")}
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      className={cn(
        "card-notice absolute inset-x-5 top-3.5 z-20 flex items-start gap-2 rounded-lg border px-2.5 py-1.5 text-xs font-medium shadow-md",
        "animate-in fade-in slide-in-from-top-1 duration-200",
        error ? "border-destructive/25 bg-[hsl(0_86%_97%)] text-destructive" : "border-success/25 bg-[hsl(145_60%_96%)] text-success",
      )}
    >
      <Icon className="mt-px h-3.5 w-3.5 shrink-0" />
      <span className="min-w-0 flex-1 leading-snug">{text}</span>
      {current.action && (
        <button
          type="button"
          className="shrink-0 rounded px-1.5 py-0.5 text-[11px] font-semibold underline underline-offset-2 hover:no-underline"
          onClick={() => { current.action!.onClick(); hide(); }}
        >
          {current.action.label}
        </button>
      )}
    </div>
  );
}
