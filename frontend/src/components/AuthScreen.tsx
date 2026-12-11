import { FormEvent, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ArrowRight, Bug, KeyRound, LogIn, UserPlus, Database, FileText, FlaskConical, Lock, MessageSquareCode, ShieldCheck } from "lucide-react";
import { api } from "../api";
import { keys, useHealth } from "../queries";
import { markSignedIn } from "../session";
import { emailTypoSuggestion } from "../lib/emailTypos";
import { checkEmail, checkName, checkNewPassword, checkRequiredPassword, useValidation } from "../lib/validation";
import { Logo } from "./brand";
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
  const [mode, setMode] = useState<"login" | "signup" | "forgot">("login");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [remember, setRemember] = useState(false);
  const health = useHealth().data;
  const notice = useCardNotice(); // pop-ups for this form appear inside the card

  const submit = useMutation({
    mutationFn: () => (mode === "login" ? api.login(email, password, remember) : api.register(name, email, password)),
    onSuccess: (user) => {
      markSignedIn(mode === "login" && remember);
      if (mode === "signup") toast.success(`Welcome to RepoLens, ${user.name.split(" ")[0]}! Your account is ready.`);
      qc.setQueryData(keys.me, user);
    },
    onError: (e) => notice.show({ kind: "error", title: mode === "login" ? "Sign-in failed" : "Could not create the account", lines: [(e as Error).message] }),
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
    email: checkEmail(email, { allowedDomains: mode === "signup" ? allowedDomains : [] }),
    password: mode === "signup" ? checkNewPassword(password) : mode === "login" ? checkRequiredPassword(password) : null,
  });

  function switchMode(next: typeof mode) {
    setMode(next);
    submit.reset();
    forgot.reset();
    notice.hide();
    // After the click has finished: the tab switches on mouse-down, and the field being left
    // reports its blur ("touched") only afterwards, which would show its error straight away.
    setTimeout(v.reset, 0);
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    // Problems show in a pop-up; a mistyped provider gets a one-click fix button in it.
    const fix = emailFix;
    if (!v.validateAll({ notify: notice.show, action: fix ? { label: "Use it", onClick: () => setEmail(fix) } : undefined })) return;
    if (mode === "forgot") forgot.mutate();
    else submit.mutate();
  }

  const heading = {
    login: { icon: LogIn, title: "Welcome back", text: "Sign in to continue to your workspace." },
    signup: { icon: UserPlus, title: "Create your account", text: "Set up your workspace in under a minute." },
    forgot: { icon: KeyRound, title: "Reset your password", text: "Enter the email address on your account and we'll send you a secure reset link." },
  }[mode];
  const HeadingIcon = heading.icon;
  const emailFix = emailTypoSuggestion(email); // "gmoul.com" -> "gmail.com": offered as a one-click fix
  const pending = mode === "forgot" ? forgot.isPending : submit.isPending;

  return (
    <div className="auth-page brand-backdrop grid min-h-full lg:grid-cols-[1.1fr_1fr]">
      {/* Brand panel */}
      <section className="relative hidden overflow-hidden lg:flex lg:flex-col lg:justify-between lg:p-12">

        <Logo className="relative" />

        <div className="relative max-w-xl space-y-8">
          <h1 className="text-[46px] font-medium leading-[1.08] tracking-tight">
            <span className="text-foreground/95">Understand any codebase</span>
            <br />
            <span className="text-gradient italic">in minutes, not weeks.</span>
          </h1>
          <p className="max-w-md text-base leading-relaxed text-muted-foreground">
            Connect a repository and get answers you can trust: code review, documentation, tests and
            SQL, every one of them grounded in your source code.
          </p>
          <div className="grid grid-cols-2 gap-3">
            {FEATURES.map(({ icon: Icon, title, text }) => (
              <div key={title} className="glass edge-light rounded-xl p-4">
                <Icon className="mb-2.5 h-5 w-5 text-brand-600" />
                <div className="text-sm font-semibold">{title}</div>
                <div className="mt-1 text-xs leading-relaxed text-muted-foreground">{text}</div>
              </div>
            ))}
          </div>
        </div>

        <div className="relative flex items-center gap-5 text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1.5"><Lock className="h-3.5 w-3.5" />Private by default</span>
          <span className="inline-flex items-center gap-1.5"><ShieldCheck className="h-3.5 w-3.5" />Industry-standard password hashing</span>
          <span className="inline-flex items-center gap-1.5"><FileText className="h-3.5 w-3.5" />Works with any language</span>
        </div>
      </section>

      {/* Form */}
      <section className="relative flex items-center justify-center px-4 py-10 sm:px-8">
        <ThemePicker className="absolute right-5 top-5" />
        <div className="w-full max-w-[400px] space-y-6">
          <Logo className="lg:hidden" />
          <div className="relative">
          {/* glow behind the card */}
          <Card className="auth-card relative overflow-hidden border-fg/[0.14] shadow-[0_30px_80px_-20px_rgba(0,0,0,0.8)] ring-1 ring-inset ring-fg/[0.04]">
            <div className="brand-gradient h-1 w-full" />
            <CardNotice {...notice} />
            <CardHeader className="items-center px-7 pb-2 pt-12 text-center">
              <span className="brand-gradient mb-3 grid h-12 w-12 place-items-center rounded-2xl shadow-lg shadow-brand-600/40 ring-1 ring-inset ring-white/20">
                <HeadingIcon className="h-5 w-5 text-white" />
              </span>
              <CardTitle className="text-2xl">{heading.title}</CardTitle>
              <CardDescription>{heading.text}</CardDescription>
            </CardHeader>
            <CardContent className="p-7 pt-4">
              {mode !== "forgot" && (
                <Tabs value={mode} onValueChange={(v) => switchMode(v as typeof mode)}>
                  <TabsList className="tabs mb-5 w-full">
                    <TabsTrigger value="login">Sign in</TabsTrigger>
                    <TabsTrigger value="signup">Create account</TabsTrigger>
                  </TabsList>
                </Tabs>
              )}
              {(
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
            {mode === "login" ? "New to RepoLens? " : mode === "signup" ? "Already have an account? " : "Remembered your password? "}
            <button
              type="button"
              className="font-medium text-accent-foreground hover:underline"
              onClick={() => switchMode(mode === "login" ? "signup" : "login")}
            >
              {mode === "login" ? "Create an account" : "Sign in"}
            </button>
          </p>
        </div>
      </section>
    </div>
  );
}
