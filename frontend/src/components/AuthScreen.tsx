import { FormEvent, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Bug, KeyRound, LogIn, MailCheck, UserPlus, Database, FileText, FlaskConical, Lock, MessageSquareCode, ShieldCheck } from "lucide-react";
import { api } from "../api";
import { keys } from "../queries";
import { Logo } from "./brand";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./ui/card";
import { Input } from "./ui/input";
import { Label } from "./ui/label";
import { Tabs, TabsList, TabsTrigger } from "./ui/tabs";

const FEATURES = [
  { icon: MessageSquareCode, title: "Ask in plain English", text: "Answers cite the exact lines, one click to open them." },
  { icon: Bug, title: "Find real bugs", text: "Every issue is checked against the code before it is saved." },
  { icon: FlaskConical, title: "Tests that actually run", text: "Generated, executed and fixed until they pass." },
  { icon: Database, title: "SQL from your schema", text: "Queries validated against your real tables." },
];

/** Log in / sign up (route /login): brand story on the left, the form on the right. */
export default function AuthScreen() {
  const qc = useQueryClient();
  const [mode, setMode] = useState<"login" | "signup" | "forgot">("login");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");

  const submit = useMutation({
    mutationFn: () => (mode === "login" ? api.login(email, password) : api.register(name, email, password)),
    onSuccess: (user) => qc.setQueryData(keys.me, user),
  });
  const forgot = useMutation({ mutationFn: () => api.forgotPassword(email) });

  function switchMode(next: typeof mode) {
    setMode(next);
    submit.reset();
    forgot.reset();
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (mode === "forgot") forgot.mutate();
    else submit.mutate();
  }

  const heading = {
    login: { icon: LogIn, title: "Welcome back", text: "Log in to continue to your repositories." },
    signup: { icon: UserPlus, title: "Create your account", text: "Start reviewing code in under a minute." },
    forgot: { icon: KeyRound, title: "Reset your password", text: "Enter your account's email and we'll send you a link to choose a new password." },
  }[mode];
  const HeadingIcon = heading.icon;
  const pending = mode === "forgot" ? forgot.isPending : submit.isPending;
  const error = (mode === "forgot" ? forgot.error : submit.error) as Error | null;

  return (
    <div className="auth-page neon-backdrop grid min-h-full lg:grid-cols-[1.1fr_1fr]">
      {/* Brand panel */}
      <section className="relative hidden overflow-hidden border-r border-white/[0.06] lg:flex lg:flex-col lg:justify-between lg:p-12">
        <div className="bg-grid pointer-events-none absolute inset-0 [mask-image:radial-gradient(ellipse_at_top_left,black,transparent_70%)]" />
        <div className="pointer-events-none absolute -left-32 top-1/3 h-96 w-96 rounded-full bg-neon-600/20 blur-[120px]" />
        <div className="pointer-events-none absolute -bottom-20 right-0 h-80 w-80 rounded-full bg-neon-500/15 blur-[110px]" />

        <Logo className="relative" />

        <div className="relative max-w-xl space-y-8">
          <div className="inline-flex items-center gap-2 rounded-full border border-neon-400/20 bg-neon-500/10 px-3 py-1 text-xs font-medium text-neon-200">
            <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-neon-400" />
            Your senior engineer, on call for every repository
          </div>
          <h1 className="text-[44px] font-bold leading-[1.08] tracking-tight">
            <span className="text-gradient">Understand any codebase</span>
            <br />
            <span className="text-foreground/90">in minutes, not weeks.</span>
          </h1>
          <p className="max-w-md text-base leading-relaxed text-muted-foreground">
            Import a GitHub repository or a ZIP. Ask questions, review bugs, generate docs, tests and SQL,
            all grounded in your actual code.
          </p>
          <div className="grid grid-cols-2 gap-3">
            {FEATURES.map(({ icon: Icon, title, text }) => (
              <div key={title} className="glass edge-light rounded-xl p-4">
                <Icon className="mb-2.5 h-5 w-5 text-neon-300" />
                <div className="text-sm font-semibold">{title}</div>
                <div className="mt-1 text-xs leading-relaxed text-muted-foreground">{text}</div>
              </div>
            ))}
          </div>
        </div>

        <div className="relative flex items-center gap-5 text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1.5"><Lock className="h-3.5 w-3.5" />Private per account</span>
          <span className="inline-flex items-center gap-1.5"><ShieldCheck className="h-3.5 w-3.5" />Passwords hashed with scrypt</span>
          <span className="inline-flex items-center gap-1.5"><FileText className="h-3.5 w-3.5" />Any language</span>
        </div>
      </section>

      {/* Form */}
      <section className="relative flex items-center justify-center px-4 py-10 sm:px-8">
        <div className="w-full max-w-[400px] space-y-6">
          <Logo className="lg:hidden" />
          <div className="relative">
          {/* glow behind the card */}
          <div className="pointer-events-none absolute -inset-6 rounded-[32px] bg-gradient-to-br from-neon-600/30 via-neon-500/10 to-transparent blur-2xl" />
          <Card className="auth-card relative overflow-hidden border-white/[0.14] bg-gradient-to-b from-neon-600/40 to-neon-700/60 shadow-[0_30px_80px_-20px_rgba(0,0,0,0.8)] ring-1 ring-inset ring-white/[0.04]">
            <div className="neon-gradient h-1 w-full" />
            <CardHeader className="items-center p-7 pb-2 text-center">
              <span className="neon-gradient mb-3 grid h-12 w-12 place-items-center rounded-2xl shadow-lg shadow-neon-600/40 ring-1 ring-inset ring-white/20">
                <HeadingIcon className="h-5 w-5 text-white" />
              </span>
              <CardTitle className="text-2xl">{heading.title}</CardTitle>
              <CardDescription>{heading.text}</CardDescription>
            </CardHeader>
            <CardContent className="p-7 pt-4">
              {mode !== "forgot" && (
                <Tabs value={mode} onValueChange={(v) => switchMode(v as typeof mode)}>
                  <TabsList className="tabs mb-5 w-full">
                    <TabsTrigger value="login">Log in</TabsTrigger>
                    <TabsTrigger value="signup">Sign up</TabsTrigger>
                  </TabsList>
                </Tabs>
              )}
              {mode === "forgot" && forgot.isSuccess ? (
                <div className="flex flex-col gap-4">
                  <Alert className="flex gap-2.5">
                    <MailCheck className="mt-0.5 h-4 w-4 shrink-0 text-neon-300" />
                    <span>
                      {forgot.data.message} If no email server is set up, the link is shown in the
                      backend terminal.
                    </span>
                  </Alert>
                  <Button size="lg" variant="secondary" className="w-full" onClick={() => switchMode("login")}>
                    Back to log in
                  </Button>
                </div>
              ) : (
              <form className="flex flex-col gap-4" onSubmit={onSubmit}>
                {mode === "signup" && (
                  <div className="grid gap-2">
                    <Label htmlFor="auth-name">Full name</Label>
                    <Input id="auth-name" placeholder="Ada Lovelace" value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" required />
                  </div>
                )}
                <div className="grid gap-2">
                  <Label htmlFor="auth-email">Email</Label>
                  <Input id="auth-email" type="email" placeholder="you@company.com" value={email}
                    onChange={(e) => setEmail(e.target.value)} autoComplete="email" required />
                </div>
                {mode !== "forgot" && (
                <div className="grid gap-2">
                  <div className="flex items-center justify-between">
                    <Label htmlFor="auth-password">Password</Label>
                    {mode === "login" && (
                      <button type="button" className="text-xs font-medium text-accent-foreground hover:underline"
                        onClick={() => switchMode("forgot")}>
                        Forgot password?
                      </button>
                    )}
                  </div>
                  <Input
                    id="auth-password"
                    type="password"
                    placeholder={mode === "signup" ? "At least 8 characters" : "••••••••"}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    autoComplete={mode === "login" ? "current-password" : "new-password"}
                    minLength={mode === "signup" ? 8 : undefined}
                    required
                  />
                </div>
                )}
                {error && <Alert variant="destructive">{error.message}</Alert>}
                <Button size="lg" className="primary group mt-1 w-full" disabled={pending}>
                  {pending ? "Please wait…" : { login: "Log in", signup: "Create account", forgot: "Send reset link" }[mode]}
                  {!pending && <ArrowRight className="transition-transform group-hover:translate-x-0.5" />}
                </Button>
              </form>
              )}
            </CardContent>
          </Card>
          </div>
          <p className="text-center text-xs text-muted-foreground">
            {mode === "login" ? "New here? " : mode === "signup" ? "Already have an account? " : "Remembered it? "}
            <button
              type="button"
              className="font-medium text-accent-foreground hover:underline"
              onClick={() => switchMode(mode === "login" ? "signup" : "login")}
            >
              {mode === "login" ? "Create an account" : "Log in instead"}
            </button>
          </p>
        </div>
      </section>
    </div>
  );
}
