import { useEffect, useRef, useState } from "react";
import { Check, Palette } from "lucide-react";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";

export const THEMES = [
  { id: "violet", name: "Violet", note: "Default", swatch: "#7c3aed" },
  { id: "blue", name: "Blue", note: "Calm and classic", swatch: "#2563eb" },
  { id: "rose", name: "Rose", note: "Warm and bold", swatch: "#e11d48" },
  { id: "emerald", name: "Emerald", note: "Fresh and natural", swatch: "#059669" },
] as const;
export type ThemeId = (typeof THEMES)[number]["id"];

const KEY = "repolens.theme"; // also read by index.html before the app loads (no colour flash)

function currentTheme(): ThemeId {
  const t = document.documentElement.dataset.theme;
  return THEMES.some((x) => x.id === t) ? (t as ThemeId) : "violet";
}

function applyTheme(id: ThemeId) {
  document.documentElement.dataset.theme = id;
  try {
    localStorage.setItem(KEY, id);
  } catch {
    /* storage unavailable: the theme still applies for this visit */
  }
}

/** Palette button with the colour themes; the choice is remembered in this browser.
 *  `fill`: the menu opens above the nearest `relative` box and is as wide as it. For the sidebar,
 *  which cuts off everything that is wider than itself. */
export default function ThemePicker({ className, fill = false }: { className?: string; fill?: boolean }) {
  const [open, setOpen] = useState(false);
  const [theme, setTheme] = useState<ThemeId>(currentTheme);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", esc); };
  }, [open]);

  return (
    <div className={cn("theme-picker", !fill && "relative", className)} ref={ref}>
      <Button variant="ghost" size="icon" className="h-8 w-8 text-muted-foreground" title="Theme" aria-label="Change theme"
        aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <Palette />
      </Button>
      {open && (
        <div
          role="menu"
          className={cn(
            "absolute z-40 rounded-xl border border-fg/10 bg-popover/95 p-1.5 shadow-2xl shadow-black/[0.07] backdrop-blur-xl",
            fill ? "inset-x-0 bottom-full mb-2" : "right-0 top-full mt-2 w-56",
          )}
        >
          <div className="px-2 pb-1.5 pt-1 text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">Theme</div>
          {THEMES.map((t) => (
            <button
              key={t.id}
              role="menuitemradio"
              aria-checked={theme === t.id}
              className={cn(
                "flex w-full items-center gap-3 rounded-lg px-2 py-2 text-left transition-colors hover:bg-fg/[0.06]",
                theme === t.id && "bg-fg/[0.05]",
              )}
              onClick={() => { applyTheme(t.id); setTheme(t.id); }}
            >
              <span className="h-7 w-7 shrink-0 rounded-lg ring-2 ring-white shadow-sm dark:ring-white/20" style={{ background: t.swatch }} />
              <span className="min-w-0 flex-1">
                <span className="block text-[13px] font-medium">{t.name}</span>
                <span className="block text-[11px] text-muted-foreground">{t.note}</span>
              </span>
              {theme === t.id && <Check className="h-4 w-4 text-brand-600" />}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
