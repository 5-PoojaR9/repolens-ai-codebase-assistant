import { FormEvent, useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ArrowRight, Bug, CircleCheck, KeyRound, MailX, RotateCw, Database, FileText, FlaskConical, Lock, MessageSquareCode, ShieldCheck, Smartphone } from "lucide-react";
import { api, needsTwoFactor, needsVerification, type TwoFactorNeeded, type User, type VerificationNeeded } from "../api";
import { keys, useHealth } from "../queries";
import { markSignedIn } from "../session";
import { emailTypoSuggestion } from "../lib/emailTypos";
import { checkEmail, checkName, checkNewPassword, checkRequiredPassword, useValidation } from "../lib/validation";
import { Logo, LogoMark } from "./brand";
import ModeToggle from "./ModeToggle";
import ThemePicker from "./ThemePicker";
import { Button } from "./ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./ui/card";
import { Input } from "./ui/input";
import { PasswordInput } from "./ui/password-input";
import { CardNotice, useCardNotice } from "./ui/card-notice";
import { Label } from "./ui/label";
import { Tabs, TabsList, TabsTrigger } from "./ui/tabs";

const FEATURES = [
  { icon: MessageSquareCode, title: "Answers with citations", text: "Every answer links to the exact lines of code it relies on." },
  { icon: Bug, title: "Verified code review", text: "Defects are confirmed against the source before they are reported." },
  { icon: FlaskConical, title: "Tests that pass", text: "Unit tests are generated, executed and refined until they pass." },
  { icon: Database, title: "Live database insight", text: "Queries validated against your schema and run read-only on your data." },
];

/** Log in / sign up (route /login): brand story on the left, the form on the right. */
export default function AuthScreen() {
  const qc = useQueryClient();
  const [mode, setMode] = useState<"login" | "signup" | "forgot" | "verify" | "twofactor">("login");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [remember, setRemember] = useState(false);
  // Email verification: the address the code was sent to, the typed code, and when it expires.
  const [verifying, setVerifying] = useState<{ email: string; fromSignup: boolean } | null>(null);
  const [code, setCode] = useState("");
  const [expiresAt, setExpiresAt] = useState(0);
  // Two-factor sign-in: the short-lived token from the password step, and the typed code.
  const [challenge, setChallenge] = useState<string | null>(null);
  const [appCode, setAppCode] = useState("");
  const [useBackup, setUseBackup] = useState(false);
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (mode !== "verify") return;
    const t = setInterval(() => setNow(Date.now()), 250);
    return () => clearInterval(t);
  }, [mode]);
  const secondsLeft = Math.max(0, Math.ceil((expiresAt - now) / 1000));

  // After each code is sent, ask whether it reached the inbox: every 4 s for the first minute,
  // then every 10 s up to 5 minutes (Brevo's report can lag the real bounce by a minute or more).
  // A bounce means the address doesn't exist: say so instead of waiting for a code that never comes.
  const [delivery, setDelivery] = useState<"bounced" | "delivered" | "pending" | "unknown">("pending");
  useEffect(() => {
    if (mode !== "verify" || !verifying) return;
    setDelivery("pending");
    let stopped = false;
    const started = Date.now();
    async function poll() {
      if (stopped) return;
      const r = await api.deliveryStatus(verifying!.email).catch(() => ({ status: "unknown" as const }));
      if (stopped) return;
      setDelivery(r.status);
      const age = Date.now() - started;
      if (r.status === "pending" && age < 5 * 60_000) setTimeout(poll, age < 60_000 ? 4000 : 10_000);
    }
    const first = setTimeout(poll, 3000);
    return () => {
      stopped = true;
      clearTimeout(first);
    };
  }, [mode, verifying, expiresAt]);
  const bounced = delivery === "bounced";
  const health = useHealth().data;
  const notice = useCardNotice(); // pop-ups for this form appear inside the card

  function signedIn(user: User, welcome: boolean) {
    markSignedIn(remember);
    if (welcome) toast.success(`Welcome to RepoLens, ${user.name.split(" ")[0]}! Your email is verified and your account is ready.`);
    qc.setQueryData(keys.me, user);
  }

  function askForCode(r: VerificationNeeded, fromSignup: boolean) {
    setVerifying({ email: r.email, fromSignup });
    setCode("");
    setExpiresAt(Date.now() + r.expires_in * 1000);
    setNow(Date.now());
    setMode("verify");
    notice.show({ kind: "success", title: `We sent a 6-digit code to ${r.email}.` });
  }

  function askForAppCode(r: TwoFactorNeeded) {
    setChallenge(r.token);
    setAppCode("");
    setUseBackup(false);
    setMode("twofactor");
    notice.hide();
  }

  const submit = useMutation({
    mutationFn: (): Promise<User | VerificationNeeded | TwoFactorNeeded> =>
      mode === "login" ? api.login(email, password, remember) : api.register(name, email, password),
    onSuccess: (r) => {
      if (needsVerification(r)) askForCode(r, mode === "signup");
      else if (needsTwoFactor(r)) askForAppCode(r);
      else signedIn(r, false);
    },
    onError: (e) => notice.show({ kind: "error", title: mode === "login" ? "Sign-in failed" : "Could not create the account", lines: [(e as Error).message] }),
  });
  const verify = useMutation({
    mutationFn: () => api.verifyEmail(verifying!.email, code, remember),
    onSuccess: (r) => (needsTwoFactor(r) ? askForAppCode(r) : signedIn(r, true)),
    onError: (e) => notice.show({ kind: "error", title: "Could not verify the code", lines: [(e as Error).message] }),
  });
  const secondStep = useMutation({
    mutationFn: () => api.twoFactor(challenge!, appCode),
    onSuccess: (user) => {
      if (user.backup_codes_left !== null) {
        toast.warning(`You used a backup code. ${user.backup_codes_left} left.`, {
          description: user.backup_codes_left <= 3
            ? "Running low: turn two-factor authentication off and on again in Account settings to get new codes."
            : "Each backup code works only once.",
        });
      }
      signedIn(user, false);
    },
    onError: (e) => {
      const message = (e as Error).message;
      if (message.includes("expired")) switchMode("login");   // start again with the password
      notice.show({ kind: "error", title: "Could not sign in", lines: [message] });
    },
  });
  const resend = useMutation({
    mutationFn: () => api.resendCode(verifying!.email),
    onSuccess: (r) => {
      setCode("");
      setExpiresAt(Date.now() + r.expires_in * 1000);
      setNow(Date.now());
      verify.reset();
      notice.show({ kind: "success", title: `A new code was sent to ${verifying!.email}.` });
    },
    onError: (e) => notice.show({ kind: "error", title: "Could not send a new code", lines: [(e as Error).message] }),
  });
  const forgot = useMutation({
    mutationFn: () => api.forgotPassword(email),
    onSuccess: () => {
      switchMode("login");
      notice.show({ kind: "success", title: "Reset link sent. Check your email." });
    },
    onError: (e) => notice.show({ kind: "error", title: "Could not send the reset link", lines: [(e as Error).message] }),
  });

  // Every field is checked here before anything is sent (the backend checks again).
  const allowedDomains = health?.email_domains ?? [];
  const v = useValidation({
    name: mode === "signup" ? checkName(name) : null,
    email: mode === "verify" || mode === "twofactor" ? null : checkEmail(email, { allowedDomains: mode === "signup" ? allowedDomains : [] }),
    password: mode === "signup" ? checkNewPassword(password) : mode === "login" ? checkRequiredPassword(password) : null,
  });

  function switchMode(next: typeof mode) {
    setMode(next);
    submit.reset();
    forgot.reset();
    verify.reset();
    secondStep.reset();
    notice.hide();
    // After the click has finished: the tab switches on mouse-down, and the field being left
    // reports its blur ("touched") only afterwards, which would show its error straight away.
    setTimeout(v.reset, 0);
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (mode === "verify") {
      if (code.length !== 6) notice.show({ kind: "error", title: "Enter the 6-digit code from the email." });
      else verify.mutate();
      return;
    }
    if (mode === "twofactor") {
      if (!appCodeReady) notice.show({ kind: "error", title: useBackup ? "Enter one of your backup codes, like abcd-efgh." : "Enter the 6-digit code from your authenticator app." });
      else secondStep.mutate();
      return;
    }
    // Problems show in a pop-up; a mistyped provider gets a one-click fix button in it.
    const fix = emailFix;
    if (!v.validateAll({ notify: notice.show, action: fix ? { label: "Use it", onClick: () => setEmail(fix) } : undefined })) return;
    if (mode === "forgot") forgot.mutate();
    else submit.mutate();
  }

  const heading = {
    login: { title: "Welcome back", text: "Sign in to continue to your workspace." },
    signup: { title: "Create your account", text: "Set up your workspace in under a minute." },
    forgot: { title: "Reset your password", text: "Enter the email address on your account and we'll send you a secure reset link." },
    verify: { title: "Verify your email", text: `Enter the 6-digit code we sent to ${verifying?.email ?? "your email"}.` },
    twofactor: useBackup
      ? { title: "Use a backup code", text: "Enter one of the backup codes you saved when you turned on two-factor authentication." }
      : { title: "Two-factor authentication", text: "Open your authenticator app and enter the 6-digit code for RepoLens." },
  }[mode];
  const appCodeReady = useBackup ? appCode.replace(/[^a-z0-9]/gi, "").length === 8 : appCode.length === 6;
  const emailFix = emailTypoSuggestion(email); // "gmoul.com" -> "gmail.com": offered as a one-click fix
  const pending = mode === "forgot" ? forgot.isPending : mode === "verify" ? verify.isPending
    : mode === "twofactor" ? secondStep.isPending : submit.isPending;

  return (
    // The content grows with the screen, so there is no empty strip in the middle or at the sides.
    <div className="auth-page brand-backdrop relative grid min-h-full lg:grid-cols-[minmax(0,1fr)_400px] lg:gap-x-12 lg:px-10 xl:grid-cols-[minmax(0,1fr)_420px] xl:gap-x-16 xl:px-16 min-[1440px]:grid-cols-[minmax(0,1fr)_480px] min-[1440px]:gap-x-20 min-[1800px]:grid-cols-[minmax(0,1fr)_540px] min-[1800px]:gap-x-24 min-[1800px]:px-24">
      {/* Brand panel */}
      <section className="relative hidden lg:flex lg:flex-col lg:justify-between lg:gap-6 lg:py-10 lg:[@media(max-height:760px)]:gap-4 lg:[@media(max-height:760px)]:py-6">

        <Logo className="relative" />

        <div className="relative space-y-6 min-[1800px]:space-y-10 [@media(max-height:760px)]:space-y-5">
          <h1 className="text-[clamp(40px,4.1vw,84px)] font-medium leading-[1.08] tracking-tight">
            <span className="text-foreground/95">Understand any codebase</span>
            <br />
            <span className="text-gradient italic">in minutes, not weeks.</span>
          </h1>
          <p className="max-w-[60ch] text-base [text-wrap:balance] leading-relaxed text-muted-foreground min-[1440px]:text-lg min-[1800px]:text-xl">
            Connect a repository and get answers you can trust: code review, documentation, tests and
            SQL, every one of them grounded in your source code.
          </p>
          <div className="grid grid-cols-2 gap-3 min-[1440px]:gap-4">
            {FEATURES.map(({ icon: Icon, title, text }) => (
              <div key={title} className="glass edge-light rounded-xl p-4 min-[1800px]:p-6">
                <Icon className="mb-2.5 h-5 w-5 text-brand-600" />
                <div className="text-sm font-semibold min-[1440px]:text-base">{title}</div>
                <div className="mt-1 text-xs leading-relaxed text-muted-foreground min-[1440px]:text-sm">{text}</div>
              </div>
            ))}
          </div>
        </div>

        <div className="relative flex items-center gap-5 text-xs text-muted-foreground min-[1440px]:text-sm">
          <span className="inline-flex items-center gap-1.5"><Lock className="h-3.5 w-3.5" />Private by default</span>
          <span className="inline-flex items-center gap-1.5"><ShieldCheck className="h-3.5 w-3.5" />Industry-standard password hashing</span>
          <span className="inline-flex items-center gap-1.5"><FileText className="h-3.5 w-3.5" />Works with any language</span>
        </div>
      </section>

      {/* Form */}
      <section className="flex items-center justify-center px-4 py-10 sm:px-8 lg:px-0 lg:[@media(max-height:760px)]:py-6">
        <div className="absolute right-5 top-5 z-10 flex items-center gap-1"><ModeToggle /><ThemePicker /></div>
        <div className="w-full max-w-[400px] space-y-6 lg:max-w-none">
          <Logo className="lg:hidden" />
          <div className="relative">
          {/* glow behind the card */}
          <Card className="auth-card relative overflow-hidden border-fg/[0.14] shadow-[0_30px_80px_-20px_rgba(0,0,0,0.8)] ring-1 ring-inset ring-fg/[0.04]">
            <div className="brand-gradient h-1 w-full" />
            <CardNotice {...notice} />
            <CardHeader className="items-center px-7 pb-2 pt-12 text-center">
              <LogoMark className="mb-3 h-12 w-12" />
              <CardTitle className="text-2xl">{heading.title}</CardTitle>
              <CardDescription>{heading.text}</CardDescription>
            </CardHeader>
            <CardContent className="p-7 pt-4">
              {mode !== "forgot" && mode !== "verify" && mode !== "twofactor" && (
                <Tabs value={mode} onValueChange={(v) => switchMode(v as typeof mode)}>
                  <TabsList className="tabs mb-5 w-full">
                    <TabsTrigger value="login">Sign in</TabsTrigger>
                    <TabsTrigger value="signup">Create account</TabsTrigger>
                  </TabsList>
                </Tabs>
              )}
              {mode === "twofactor" ? (
              <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
                <div className="grid gap-2">
                  <Label htmlFor="auth-app-code">{useBackup ? "Backup code" : "Authentication code"}</Label>
                  {useBackup ? (
                    <Input id="auth-app-code" autoComplete="off" autoFocus maxLength={12} placeholder="abcd-efgh"
                      value={appCode} onChange={(e) => setAppCode(e.target.value.toLowerCase().slice(0, 12))}
                      className="h-12 text-center font-mono text-xl tracking-[0.2em]" />
                  ) : (
                    <Input id="auth-app-code" inputMode="numeric" autoComplete="one-time-code" autoFocus maxLength={6}
                      placeholder="••••••" value={appCode}
                      onChange={(e) => setAppCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
                      className="h-12 text-center font-mono text-2xl tracking-[0.5em]" />
                  )}
                  <p className="text-xs text-muted-foreground">
                    {useBackup ? "Each backup code works only once." : "The code changes every 30 seconds."}
                  </p>
                </div>
                <Button size="lg" className="primary group mt-1 w-full" disabled={pending || !appCodeReady}>
                  {pending ? "Please wait…" : "Verify and sign in"}
                  {!pending && <ArrowRight className="transition-transform group-hover:translate-x-0.5" />}
                </Button>
                <Button type="button" variant="ghost" size="sm" onClick={() => { setUseBackup(!useBackup); setAppCode(""); notice.hide(); }}>
                  {useBackup ? <><Smartphone />Use the code from my app</> : <><KeyRound />Lost your phone? Use a backup code</>}
                </Button>
              </form>
              ) : mode === "verify" ? (
              <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
                <div className="grid gap-2">
                  <Label htmlFor="auth-code">Verification code</Label>
                  <Input id="auth-code" inputMode="numeric" autoComplete="one-time-code" autoFocus maxLength={6}
                    placeholder="••••••" value={code}
                    onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
                    className="h-12 text-center font-mono text-2xl tracking-[0.5em]" />
                  {!bounced && (
                    <p className={"text-xs " + (secondsLeft ? "text-muted-foreground" : "text-destructive")}>
                      {secondsLeft
                        ? `The code expires in ${secondsLeft} second${secondsLeft === 1 ? "" : "s"}.`
                        : "This code has expired. Send a new one."}
                    </p>
                  )}
                  {delivery === "delivered" && (
                    <p className="flex items-center gap-1.5 text-xs text-emerald-600 dark:text-emerald-400">
                      <CircleCheck className="h-3.5 w-3.5" />Delivered. Check your inbox (and the Spam folder).
                    </p>
                  )}
                </div>
                {bounced && (
                  <div role="alert" className="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-[13px]">
                    <div className="flex items-center gap-2 font-semibold text-destructive">
                      <MailX className="h-4 w-4" />This email address doesn't seem to exist
                    </div>
                    <p className="mt-1 text-muted-foreground">
                      We couldn't deliver the code to <strong className="text-foreground">{verifying?.email}</strong>: its
                      mail server says there is no such inbox. Check the address for typos and try again.
                    </p>
                    <Button type="button" size="sm" variant="outline" className="mt-2.5"
                      onClick={() => switchMode(verifying?.fromSignup ? "signup" : "login")}>
                      Use a different email
                    </Button>
                  </div>
                )}
                <Button size="lg" className="primary group mt-1 w-full" disabled={pending || bounced || code.length !== 6}>
                  {pending ? "Please wait…" : "Verify and continue"}
                  {!pending && <ArrowRight className="transition-transform group-hover:translate-x-0.5" />}
                </Button>
                <Button type="button" variant="ghost" size="sm" disabled={secondsLeft > 0 || resend.isPending || bounced}
                  onClick={() => resend.mutate()}>
                  <RotateCw />{secondsLeft > 0 ? `Send a new code (in ${secondsLeft}s)` : "Send a new code"}
                </Button>
              </form>
              ) : (
              <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
                {mode === "signup" && (
                  <div className="grid gap-2">
                    <Label htmlFor="auth-name">Full name</Label>
                    <Input id="auth-name" placeholder="Your full name" value={name} onChange={(e) => setName(e.target.value)}
                      onBlur={() => v.touch("name")} autoComplete="name"
                      aria-invalid={!!v.error("name")} />
                  </div>
                )}
                <div className="grid gap-2">
                  <Label htmlFor="auth-email">Work email</Label>
                  <Input id="auth-email" type="email" placeholder="you@company.com" value={email}
                    onChange={(e) => setEmail(e.target.value)} onBlur={() => v.touch("email")} autoComplete="email"
                    aria-invalid={!!v.error("email")} />
                </div>
                {mode !== "forgot" && (
                <div className="grid gap-2">
                  <Label htmlFor="auth-password">Password</Label>
                  <PasswordInput
                    id="auth-password"
                    placeholder={mode === "signup" ? "At least 8 characters" : "••••••••"}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    onBlur={() => v.touch("password")}
                    autoComplete={mode === "login" ? "current-password" : "new-password"}
                    aria-invalid={!!v.error("password")}
                   
                  />
                  {mode === "login" && (
                    <button type="button" className="forgot-link -mt-0.5 justify-self-end text-xs font-medium text-accent-foreground hover:underline"
                      onClick={() => switchMode("forgot")}>
                      Forgot password?
                    </button>
                  )}
                </div>
                )}
                {mode === "login" && (
                  <label className="keep-signed-in flex cursor-pointer select-none items-center gap-2 text-[13px] text-muted-foreground">
                    <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)}
                      className="h-4 w-4 cursor-pointer rounded border-input accent-[rgb(var(--brand-600))]" />
                    Keep me signed in for 14 days
                  </label>
                )}
                <Button size="lg" className="primary group mt-1 w-full" disabled={pending}>
                  {pending ? "Please wait…" : { login: "Sign in", signup: "Create account", forgot: "Send reset link" }[mode]}
                  {!pending && <ArrowRight className="transition-transform group-hover:translate-x-0.5" />}
                </Button>
              </form>
              )}
            </CardContent>
          </Card>
          </div>
          <p className="text-center text-xs text-muted-foreground">
            {{ login: "New to RepoLens? ", signup: "Already have an account? ", forgot: "Remembered your password? ",
               verify: "Used the wrong email? ", twofactor: "Not you? " }[mode]}
            <button
              type="button"
              className="font-medium text-accent-foreground hover:underline"
              onClick={() => switchMode(mode === "login" ? "signup" : mode === "verify" && verifying?.fromSignup ? "signup" : "login")}
            >
              {mode === "login" ? "Create an account" : mode === "verify" ? "Go back" : "Sign in"}
            </button>
          </p>
        </div>
      </section>
    </div>
  );
}
