import { useSyncExternalStore } from "react";
import { Moon, Sun } from "lucide-react";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";

export type Mode = "light" | "dark";

const KEY = "repolens.mode"; // also read by index.html before the app loads (no white flash)
const CHANGED = "repolens-mode";

/* The `dark` class on <html> is the one source of truth; src/index.css holds the dark colours. */
const current = (): Mode => (document.documentElement.classList.contains("dark") ? "dark" : "light");

function apply(mode: Mode) {
  document.documentElement.classList.toggle("dark", mode === "dark");
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", mode === "dark" ? "#0f0e16" : "#f7f6fd");
  window.dispatchEvent(new Event(CHANGED));
}

/** Cross-fade the whole page, so everything changes together. Browsers without view transitions,
 *  and people who asked their device for less motion, get an instant switch. */
function fadeTo(mode: Mode) {
  const doc = document as Document & { startViewTransition?: (update: () => void) => { ready: Promise<void> } };
  if (!doc.startViewTransition || matchMedia("(prefers-reduced-motion: reduce)").matches) return apply(mode);
  doc.startViewTransition(() => apply(mode)).ready.catch(() => { /* skipped by a quick second click: already applied */ });
}

function subscribe(update: () => void) {
  // Another open tab changed it: follow along.
  const other = (e: StorageEvent) => { if (e.key === KEY && e.newValue) apply(e.newValue === "dark" ? "dark" : "light"); };
  window.addEventListener(CHANGED, update);
  window.addEventListener("storage", other);
  return () => { window.removeEventListener(CHANGED, update); window.removeEventListener("storage", other); };
}

export const useMode = () => useSyncExternalStore(subscribe, current);

/** Sun/moon button: switches between light and dark; the choice is remembered in this browser. */
export default function ModeToggle({ className }: { className?: string }) {
  const next: Mode = useMode() === "dark" ? "light" : "dark";
  const label = `Switch to ${next} mode`;
  return (
    <Button type="button" variant="ghost" size="icon" className={cn("mode-toggle h-8 w-8 text-muted-foreground", className)}
      title={label} aria-label={label}
      onClick={() => {
        fadeTo(next);
        try {
          localStorage.setItem(KEY, next);
        } catch {
          /* storage unavailable: the mode still applies for this visit */
        }
      }}>
      {next === "dark" ? <Moon /> : <Sun />}
    </Button>
  );
}
