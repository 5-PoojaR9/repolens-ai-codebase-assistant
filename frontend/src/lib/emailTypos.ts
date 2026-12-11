/** Typos of the big email providers ("gmoul.com" -> "gmail.com"). Mirrors the backend check in
 *  backend/app/services/auth.py (email_typo_suggestion), which refuses such sign-ups. */
const PROVIDERS = [
  "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "yahoo.co.uk", "ymail.com",
  "outlook.com", "hotmail.com", "live.com", "msn.com", "icloud.com", "me.com", "aol.com",
  "protonmail.com", "proton.me", "zoho.com", "yandex.com", "gmx.com", "rediffmail.com",
];
const TLD_TYPOS: Record<string, string> = {
  con: "com", cmo: "com", cm: "com", co: "com", om: "com", comm: "com",
  coom: "com", c0m: "com", vom: "com", xom: "com", ocm: "com", cpm: "com",
};

function editDistance(a: string, b: string): number {
  let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    for (let j = 1; j <= b.length; j++) {
      cur.push(Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1)));
    }
    prev = cur;
  }
  return prev[b.length];
}

/** "pooja@gmoul.com" -> "pooja@gmail.com"; null when the address looks intended. */
export function emailTypoSuggestion(email: string): string | null {
  const value = email.trim().toLowerCase();
  const at = value.lastIndexOf("@");
  if (at <= 0) return null;
  const local = value.slice(0, at);
  const domain = value.slice(at + 1);
  if (!domain.includes(".") || PROVIDERS.includes(domain)) return null;
  const dot = domain.indexOf(".");
  const name = domain.slice(0, dot);
  const rest = domain.slice(dot + 1);
  const fixedRest = TLD_TYPOS[rest] ?? rest;
  let best: [number, string] | null = null;
  for (const known of PROVIDERS) {
    const kdot = known.indexOf(".");
    const kname = known.slice(0, kdot);
    if (fixedRest !== known.slice(kdot + 1)) continue;
    const d = editDistance(name, kname);
    if (d === 0 && rest !== known.slice(kdot + 1)) return `${local}@${known}`;
    if (d > 0 && d <= (kname.length <= 4 ? 1 : 2) && (!best || d < best[0])) best = [d, known];
  }
  return best ? `${local}@${best[1]}` : null;
}
