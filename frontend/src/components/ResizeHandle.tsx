import { useLayoutEffect, useRef, useState } from "react";
import { cn } from "../lib/utils";

/** The side that is closed: the left pane (chat, findings or schema), the code, or neither. */
export type Closed = "left" | "code" | null;

const KEY = "repolens.split";
const DEFAULT = 52; // the left pane's share of the width, in %
const STEP = 2;

// Smallest open sizes in px, less on narrow windows. Keep the same as --left-width in App.tsx.
const smallest = (width: number) => ({ left: Math.min(280, width * 0.45), code: Math.min(180, width * 0.35) });

function saved(): number {
  try {
    const n = Number(localStorage.getItem(KEY));
    return n > 0 && n < 100 ? n : DEFAULT;
  } catch {
    return DEFAULT;
  }
}

/**
 * The line between the chat and the code. Like in VS Code, it can be dragged all the way to either
 * edge: that closes the pane, and dragging it back out opens it again. Arrow keys work too, and a
 * double-click resets it. It sets CSS variables on its parent directly, so the chat is not
 * re-rendered while dragging.
 */
export default function ResizeHandle({ closed, onClosed }: { closed: Closed; onClosed: (c: Closed) => void }) {
  const ref = useRef<HTMLDivElement>(null);
  const press = useRef<{ x: number; grab: number } | null>(null);
  const [open, setOpen] = useState(saved);                   // size when both panes are open, in %
  const [drag, setDrag] = useState<number | null>(null);     // position while dragging, in %
  const at = drag ?? (closed === "left" ? 0 : closed === "code" ? 100 : open);

  useLayoutEffect(() => {
    const parent = ref.current!.parentElement!;
    parent.style.setProperty("--split", `${drag ?? open}%`);
    parent.toggleAttribute("data-dragging", drag !== null);
  }, [drag, open]);

  const box = () => ref.current!.parentElement!.getBoundingClientRect();

  /** Let go at `value` %: near an edge the pane closes, otherwise it stays at a usable size. */
  const settle = (value: number) => {
    const { width } = box();
    const min = smallest(width);
    const left = (value / 100) * width;
    setDrag(null);
    if (left < min.left / 2) return onClosed("left");
    if (width - left < min.code / 2) return onClosed("code");
    const next = (Math.min(width - min.code, Math.max(min.left, left)) / width) * 100;
    setOpen(next);
    onClosed(null);
    try {
      localStorage.setItem(KEY, next.toFixed(2));
    } catch {
      /* storage unavailable: the size just isn't remembered */
    }
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    const { width } = box();
    const min = smallest(width);
    const low = (min.left / width) * 100;
    const high = 100 - (min.code / width) * 100;
    let to: number;
    if (e.key === "Home") to = 0;
    else if (e.key === "End") to = 100;
    else if (e.key === "ArrowLeft") to = closed === "code" ? high : at <= low + 0.1 ? 0 : at - STEP;
    else if (e.key === "ArrowRight") to = closed === "left" ? low : at >= high - 0.1 ? 100 : at + STEP;
    else return;
    e.preventDefault();
    settle(to);
  };

  const release = () => {
    press.current = null;
    if (drag !== null) settle(drag);
  };

  return (
    <div
      ref={ref}
      role="separator"
      aria-orientation="vertical"
      aria-label="Resize chat and code"
      aria-valuenow={Math.round(at)}
      aria-valuemin={0}
      aria-valuemax={100}
      tabIndex={0}
      title={closed ? "Drag to open" : "Drag to resize. Double-click to reset."}
      // Mostly on the code side of the line, so the chat's scrollbar can still be grabbed, and always
      // inside the window, so a closed pane can be pulled back out.
      className="resize-handle group absolute inset-y-0 left-[clamp(0px,var(--left-width)-4px,100%-10px)] z-20 hidden w-[10px] cursor-col-resize touch-none select-none outline-none md:block"
      onPointerDown={(e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        e.currentTarget.focus({ preventScroll: true });
        e.currentTarget.setPointerCapture(e.pointerId);
        const r = e.currentTarget.getBoundingClientRect();
        press.current = { x: e.clientX, grab: e.clientX - (r.left + 4) };
      }}
      onPointerMove={(e) => {
        if (!press.current || (drag === null && Math.abs(e.clientX - press.current.x) < 3)) return;
        const b = box();
        if (drag === null) {
          // While dragging, a pane keeps its smallest layout and slides out of view instead of being squashed.
          const min = smallest(b.width);
          ref.current!.parentElement!.style.setProperty("--min-left", `${min.left}px`);
          ref.current!.parentElement!.style.setProperty("--min-code", `${min.code}px`);
          if (closed) onClosed(null);
        }
        setDrag(Math.min(100, Math.max(0, ((e.clientX - press.current.grab - b.left) / b.width) * 100)));
      }}
      onPointerUp={release}
      onLostPointerCapture={release}
      onDoubleClick={() => settle(DEFAULT)}
      onKeyDown={onKeyDown}
    >
      <span className={cn(
        "absolute inset-y-0 left-[2px] w-1 transition-colors duration-150 group-hover:bg-brand-600 group-hover:delay-150 group-focus-visible:bg-brand-600",
        drag !== null && "bg-brand-600",
      )} />
      <span className={cn(
        "absolute left-[2.5px] top-1/2 flex -translate-y-1/2 flex-col gap-[3px] transition-opacity group-hover:opacity-0",
        drag !== null && "opacity-0",
      )}>
        {[0, 1, 2].map((i) => <i key={i} className="h-[3px] w-[3px] rounded-full bg-fg/60" />)}
      </span>
    </div>
  );
}
