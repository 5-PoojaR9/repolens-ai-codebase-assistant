import { FormEvent, useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Check, Copy, Download, ShieldCheck, ShieldOff } from "lucide-react";
import { api, type TwoFactorSetup, type User } from "../api";
import { keys } from "../queries";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { Label } from "./ui/label";
import { PasswordInput } from "./ui/password-input";

type Step = "idle" | "password" | "scan" | "codes" | "disable";

/** Account settings: turn two-factor authentication (authenticator app) on or off.
 *  On: password -> scan the QR code -> type the first code -> save the backup codes. */
export default function TwoFactorCard({ user, open }: { user: User; open: boolean }) {
  const qc = useQueryClient();
  const [step, setStep] = useState<Step>("idle");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [setup, setSetup] = useState<TwoFactorSetup | null>(null);
  const [backupCodes, setBackupCodes] = useState<string[]>([]);
  const [copied, setCopied] = useState<"key" | "codes" | null>(null);

  useEffect(() => {   // a fresh start every time the dialog opens
    if (open) reset("idle");
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps

  function reset(next: Step) {
    setStep(next);
    setPassword("");
    setCode("");
    if (next === "idle") {
      setSetup(null);
      setBackupCodes([]);
    }
  }

  const fail = (title: string) => (e: unknown) => toast.error(title, { description: (e as Error).message });
  const start = useMutation({
    mutationFn: () => api.startTwoFactor(password),
    onSuccess: (s) => { setSetup(s); reset("scan"); },
    onError: fail("Could not start the setup"),
  });
  const enable = useMutation({
    mutationFn: () => api.enableTwoFactor(code),
    onSuccess: (r) => {
      setBackupCodes(r.backup_codes);
      qc.setQueryData(keys.me, r.user);
      setStep("codes");
      toast.success("Two-factor authentication is on", { description: "Other devices were signed out." });
    },
    onError: fail("Could not turn it on"),
  });
  const disable = useMutation({
    mutationFn: () => api.disableTwoFactor(password, code),
    onSuccess: (u) => {
      qc.setQueryData(keys.me, u);
      reset("idle");
      toast.success("Two-factor authentication is off");
    },
    onError: fail("Could not turn it off"),
  });

  function copy(text: string, what: "key" | "codes") {
    navigator.clipboard.writeText(text).catch(() => {});
    setCopied(what);
    setTimeout(() => setCopied(null), 1500);
  }

  function download() {
    const text = `RepoLens backup codes for ${user.email}\nEach code works once, if you can't use your authenticator app.\n\n${backupCodes.join("\n")}\n`;
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
    a.download = "repolens-backup-codes.txt";
    a.click();
    URL.revokeObjectURL(a.href);
  }

  const submit = (fn: () => void) => (e: FormEvent) => { e.preventDefault(); fn(); };
  const codeOk = /^\d{6}$/.test(code) || code.replace(/[^a-z0-9]/gi, "").length === 8;
  const cancel = <Button type="button" variant="outline" onClick={() => reset("idle")}>Cancel</Button>;

  return (
    <div className="two-factor space-y-3 rounded-xl border border-fg/10 bg-fg/[0.02] p-4">
      <div className="flex items-center justify-between gap-3">
        <h3 className="flex items-center gap-2 text-sm font-semibold">
          <ShieldCheck className="h-4 w-4 text-brand-600" />Two-factor authentication
        </h3>
        <span className={"rounded-full px-2 py-0.5 text-[11px] font-medium " + (user.two_factor
          ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300" : "bg-fg/[0.06] text-muted-foreground")}>
          {user.two_factor ? "On" : "Off"}
        </span>
      </div>

      {step === "idle" && (user.two_factor ? (
        <>
          <p className="text-xs text-muted-foreground">Signing in needs your password and a code from your authenticator app.</p>
          <Button variant="outline" size="sm" onClick={() => reset("disable")}><ShieldOff />Turn off…</Button>
        </>
      ) : (
        <>
          <p className="text-xs text-muted-foreground">
            Add a second step to signing in: a 6-digit code from an authenticator app such as Google Authenticator or
            Microsoft Authenticator. A stolen password alone is then not enough.
          </p>
          <Button variant="outline" size="sm" onClick={() => reset("password")}><ShieldCheck />Turn on…</Button>
        </>
      ))}

      {step === "password" && (
        <form className="grid gap-2.5" onSubmit={submit(() => password && start.mutate())} noValidate>
          <Label htmlFor="tf-password">Enter your password to continue</Label>
          <PasswordInput id="tf-password" autoFocus value={password} onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password" />
          <div className="flex gap-2">
            <Button className="primary" disabled={!password || start.isPending}>{start.isPending ? "Please wait…" : "Continue"}</Button>
            {cancel}
          </div>
        </form>
      )}

      {step === "scan" && setup && (
        <form className="grid gap-3" onSubmit={submit(() => /^\d{6}$/.test(code) && enable.mutate())} noValidate>
          <p className="text-xs text-muted-foreground"><strong className="text-foreground">1.</strong> Scan this QR code with your authenticator app.</p>
          <img src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(setup.qr_svg)}`} alt="QR code for your authenticator app"
            className="mx-auto h-44 w-44 rounded-lg bg-white p-1" />
          <div className="text-xs text-muted-foreground">
            Can't scan it? Enter this key in the app:
            <div className="mt-1 flex items-center gap-2">
              <code className="flex-1 break-all rounded-md bg-fg/[0.05] px-2 py-1.5 font-mono text-[12px] text-foreground">
                {setup.secret.match(/.{1,4}/g)?.join(" ")}
              </code>
              <Button type="button" variant="outline" size="xs" onClick={() => copy(setup.secret, "key")}>
                {copied === "key" ? <Check /> : <Copy />}{copied === "key" ? "Copied" : "Copy"}
              </Button>
            </div>
          </div>
          <Label htmlFor="tf-code" className="text-xs font-normal text-muted-foreground">
            <strong className="text-foreground">2.</strong> Enter the 6-digit code the app shows.
          </Label>
          <Input id="tf-code" inputMode="numeric" autoComplete="one-time-code" maxLength={6} placeholder="••••••"
            value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
            className="h-11 text-center font-mono text-xl tracking-[0.4em]" />
          <div className="flex gap-2">
            <Button className="primary" disabled={code.length !== 6 || enable.isPending}>{enable.isPending ? "Checking…" : "Turn on"}</Button>
            {cancel}
          </div>
        </form>
      )}

      {step === "codes" && (
        <div className="grid gap-3">
          <p className="text-xs text-muted-foreground">
            <strong className="text-foreground">Save your backup codes.</strong> If you lose your phone, each one signs you in once.
            They won't be shown again.
          </p>
          <ul className="backup-codes grid grid-cols-2 gap-1.5 rounded-lg bg-fg/[0.04] p-3 font-mono text-[13px]">
            {backupCodes.map((c) => <li key={c} className="text-center">{c}</li>)}
          </ul>
          <div className="flex flex-wrap gap-2">
            <Button type="button" variant="outline" size="sm" onClick={() => copy(backupCodes.join("\n"), "codes")}>
              {copied === "codes" ? <Check /> : <Copy />}{copied === "codes" ? "Copied" : "Copy"}
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={download}><Download />Download</Button>
            <Button type="button" className="primary ml-auto" size="sm" onClick={() => reset("idle")}>I've saved them</Button>
          </div>
        </div>
      )}

      {step === "disable" && (
        <form className="grid gap-2.5" onSubmit={submit(() => password && codeOk && disable.mutate())} noValidate>
          <Label htmlFor="tf-off-password">Your password</Label>
          <PasswordInput id="tf-off-password" autoFocus value={password} onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password" />
          <Label htmlFor="tf-off-code">A code from your app (or a backup code)</Label>
          <Input id="tf-off-code" autoComplete="one-time-code" maxLength={12} placeholder="123456" value={code}
            onChange={(e) => setCode(e.target.value.trim().slice(0, 12))} className="font-mono" />
          <div className="flex gap-2">
            <Button variant="destructive" disabled={!password || !codeOk || disable.isPending}>
              {disable.isPending ? "Turning off…" : "Turn off"}
            </Button>
            {cancel}
          </div>
        </form>
      )}
    </div>
  );
}
