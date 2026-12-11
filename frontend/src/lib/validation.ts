/**
 * Form validation in the browser: every field is checked before anything is sent. On submit the
 * problems appear in a pop-up that closes by itself, and the wrong fields get a red border until
 * they are fixed. The backend repeats the same checks (it never trusts the browser).
 */
import { useCallback, useMemo, useState } from "react";
import { toast } from "sonner";
import { emailTypoSuggestion } from "./emailTypos";

export const MIN_PASSWORD = 8;
export const MAX_PASSWORD = 200;
const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const NAME_RE = /^[\p{L}][\p{L}\p{M} .'-]*$/u; // letters, spaces, . ' - (any language)
const GITHUB_URL_RE = /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+?(\.git)?\/?$/;
const BRANCH_RE = /^[\w./-]{1,100}$/;

// ---------------------------------------------------------------- single-field rules
// Each returns an error message, or null when the value is fine.

export function checkName(v: string): string | null {
  const name = v.trim().replace(/\s+/g, " ");
  if (!name) return "Enter your name.";
  if (name.length < 2) return "Your name must be at least 2 characters.";
  if (name.length > 80) return "Your name can be at most 80 characters.";
  if (!NAME_RE.test(name)) return "Your name can only contain letters.";
  return null;
}

export function checkEmail(v: string, opts: { allowedDomains?: string[] } = {}): string | null {
  const email = v.trim().toLowerCase();
  if (!email) return "Enter your email address.";
  if (email.length > 200 || !EMAIL_RE.test(email)) return "Enter a valid email address.";
  const fix = emailTypoSuggestion(email);
  if (fix) return `Did you mean ${fix}?`;
  const allowed = opts.allowedDomains ?? [];
  if (allowed.length && !allowed.includes(email.split("@")[1])) {
    return `Use a supported email, e.g. @${allowed[0]}`;
  }
  return null;
}

/** For choosing a NEW password (sign up, reset, change). */
export function checkNewPassword(v: string): string | null {
  if (!v) return "Enter a password.";
  if (v.length < MIN_PASSWORD) return `Password must be at least ${MIN_PASSWORD} characters.`;
  if (v.length > MAX_PASSWORD) return `Password can be at most ${MAX_PASSWORD} characters.`;
  if (v.trim() !== v) return "Password can't start or end with a space.";
  return null;
}

/** For typing an EXISTING password (sign in, confirming a change). */
export function checkRequiredPassword(v: string, what = "your password"): string | null {
  return v ? null : `Enter ${what}.`;
}

export function checkConfirm(v: string, password: string): string | null {
  if (!v) return "Type the new password again.";
  return v === password ? null : "The two passwords are not the same.";
}

export function checkGithubUrl(v: string): string | null {
  const url = v.trim();
  if (!url) return "Paste the repository link.";
  if (!url.startsWith("https://github.com/")) return "The link must start with https://github.com/";
  if (!GITHUB_URL_RE.test(url)) return "Use a link like github.com/owner/repo";
  return null;
}

export function checkBranch(v: string): string | null {
  const b = v.trim();
  if (!b) return null; // optional
  return BRANCH_RE.test(b) ? null : "The branch name has invalid characters.";
}

export function checkRequired(v: string, label: string): string | null {
  return v.trim() ? null : `Enter the ${label}.`;
}

export function checkPort(v: string): string | null {
  if (!v.trim()) return null; // optional: the default port is used
  const n = Number(v);
  return Number.isInteger(n) && n >= 1 && n <= 65535 ? null : "Use a port number between 1 and 65535.";
}

// ---------------------------------------------------------------- form helper
const EMPTY_FIELD = /^(Enter (your|a|the) |Type the new password again|Paste the repository link)/;

/** One short line for the pop-up (messages are in form order: name, email, password...):
 *  - empty fields first: "Please fill in all required fields." (or the one field's own message)
 *  - otherwise the actual problem, the first one; fixing it and submitting again shows the next.
 *  The fields with problems are also outlined in red. */
export function summarize(messages: string[]): string {
  const empty = messages.filter((m) => EMPTY_FIELD.test(m));
  if (empty.length > 1) return "Please fill in all required fields.";
  if (empty.length === 1) return empty[0];
  return messages[0];
}

type Errors<K extends string> = Partial<Record<K, string | null>>;

/**
 * const v = useValidation({ email: checkEmail(email), password: ... });
 * <Input aria-invalid={!!v.error("email")} />          red border after a failed submit
 * onSubmit: if (!v.validateAll()) return;              pop-up with the problems
 */
export function useValidation<K extends string>(errors: Errors<K>) {
  const [submitted, setSubmitted] = useState(false);
  const messages = useMemo(() => Object.values(errors).filter(Boolean) as string[], [errors]);

  return {
    /** The problem with this field once the form was submitted (for the red border), or null. */
    error: (field: K): string | null => (submitted ? errors[field] ?? null : null),
    /** Kept so forms can call it on blur; checking happens on submit. */
    touch: useCallback((_field: K) => {}, []),
    /** Call on submit: true when the form can be sent, otherwise shows the problems in a pop-up. */
    validateAll: (opts: {
      action?: { label: string; onClick: () => void };
      /** Show the problems somewhere else than the page pop-up (e.g. inside the login card). */
      notify?: (n: { kind: "error"; title: string; lines?: string[]; action?: { label: string; onClick: () => void } }) => void;
    } = {}) => {
      setSubmitted(true);
      if (!messages.length) return true;
      const title = summarize(messages);
      // The typo fix button ("Use name@gmail.com") goes with the typo message only.
      const action = title.startsWith("Did you mean") ? opts.action : undefined;
      if (opts.notify) opts.notify({ kind: "error", title, action });
      else toast.error(title, { duration: 2000, action });
      return false;
    },
    /** Forget the red borders (e.g. when switching between Sign in and Create account). */
    reset: () => setSubmitted(false),
  };
}
