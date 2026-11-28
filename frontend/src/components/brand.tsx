import { Code2 } from "lucide-react";
import type { Repo } from "../api";
import { cn } from "../lib/utils";

/** App logo: gradient tile with a code glyph, plus the wordmark. */
export function Logo({ className, withText = true }: { className?: string; withText?: boolean }) {
  return (
    <span className={cn("inline-flex items-center gap-2.5", className)}>
      <span className="brand-gradient grid h-8 w-8 place-items-center rounded-lg shadow-lg shadow-neon-600/30 ring-1 ring-inset ring-white/20">
        <Code2 className="h-[18px] w-[18px] text-white" strokeWidth={2.5} />
      </span>
      {withText && (
        <span className="flex flex-col leading-none">
          <span className="text-[15px] font-semibold tracking-tight text-foreground">RepoLens</span>
          <span className="mt-0.5 text-[10px] font-medium uppercase tracking-[0.14em] text-muted-foreground">AI Software Engineer</span>
        </span>
      )}
    </span>
  );
}

const AVATAR_GRADIENTS = [
  "from-[#2fa87e] to-[#0B5844]",
  "from-sky-500 to-neon-500",
  "from-emerald-500 to-teal-500",
  "from-amber-500 to-orange-500",
  "from-rose-500 to-pink-500",
];

function hash(s: string) {
  let h = 0;
  for (const c of s) h = (h * 31 + c.charCodeAt(0)) >>> 0;
  return h;
}

/** Round avatar with the person's initials. */
export function UserAvatar({ name, className }: { name: string; className?: string }) {
  const initials = name.trim().split(/\s+/).slice(0, 2).map((w) => w[0]?.toUpperCase()).join("") || "?";
  return (
    <span
      className={cn(
        "grid h-8 w-8 shrink-0 place-items-center rounded-full bg-gradient-to-br text-xs font-semibold text-white ring-2 ring-white/10",
        AVATAR_GRADIENTS[hash(name) % AVATAR_GRADIENTS.length],
        className,
      )}
    >
      {initials}
    </span>
  );
}

/** GitHub-style language colours. */
const LANG_COLOR: Record<string, string> = {
  python: "#3572A5", java: "#b07219", javascript: "#f1e05a", typescript: "#3178c6", go: "#00ADD8",
  rust: "#dea584", ruby: "#701516", php: "#4F5D95", c: "#555555", cpp: "#f34b7d", csharp: "#178600",
  kotlin: "#A97BFF", swift: "#F05138", scala: "#c22d40", sql: "#e38c00", html: "#e34c26", css: "#563d7c",
  markdown: "#083fa1", shell: "#89e051", bash: "#89e051", json: "#cbcb41", yaml: "#cb171e",
};

export function mainLanguage(repo: Repo): string | null {
  const code = Object.entries(repo.languages ?? {})
    .filter(([l]) => !["markdown", "json", "yaml", "text", "toml"].includes(l.toLowerCase()))
    .sort((a, b) => b[1] - a[1]);
  return code[0]?.[0] ?? Object.keys(repo.languages ?? {})[0] ?? null;
}

export function langColor(lang: string | null): string {
  return (lang && LANG_COLOR[lang.toLowerCase()]) || "#187E5F";
}

/** Square repo icon: first letter on a tile tinted with the main language's colour. */
export function RepoAvatar({ repo, className }: { repo: Repo; className?: string }) {
  const color = langColor(mainLanguage(repo));
  return (
    <span
      className={cn("grid h-8 w-8 shrink-0 place-items-center rounded-lg text-[13px] font-bold uppercase ring-1 ring-inset", className)}
      style={{ background: `${color}26`, color, boxShadow: `inset 0 0 0 1px ${color}40` }}
    >
      {repo.name.replace(/[^a-z0-9]/gi, "")[0] ?? "R"}
    </span>
  );
}

/** Small "● Python" label. */
export function LangDot({ lang }: { lang: string | null }) {
  if (!lang) return null;
  return (
    <span className="inline-flex items-center gap-1.5 capitalize">
      <span className="h-2 w-2 rounded-full" style={{ background: langColor(lang) }} />
      {lang}
    </span>
  );
}
