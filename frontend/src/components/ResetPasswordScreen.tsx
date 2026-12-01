import { FormEvent, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ArrowRight, KeyRound } from "lucide-react";
import { api } from "../api";
import { keys } from "../queries";
import { Logo } from "./brand";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./ui/card";
import { Input } from "./ui/input";
import { Label } from "./ui/label";

const MIN_PASSWORD = 8;

/** Route /reset-password?token=...: the page a "forgot password" link opens. */
export default function ResetPasswordScreen() {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "";
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [mismatch, setMismatch] = useState(false);

  const link = useQuery({
    queryKey: ["reset-link", token],
    queryFn: () => api.checkResetLink(token),
    enabled: !!token,
    retry: false,
  });
  const reset = useMutation({
    mutationFn: () => api.resetPassword(token, password),
    onSuccess: (user) => {
      qc.setQueryData(keys.me, user);
      navigate("/repos", { replace: true });
    },
  });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (password !== confirm) {
      setMismatch(true);
      return;
    }
    setMismatch(false);
    reset.mutate();
  }

  const invalid = !token || link.data?.valid === false;

  return (
    <div className="auth-page neon-backdrop flex min-h-full items-center justify-center px-4 py-10">
      <div className="w-full max-w-[400px] space-y-6">
        <Logo />
        <Card className="auth-card relative overflow-hidden border-white/[0.14] bg-gradient-to-b from-neon-600/40 to-neon-700/60 shadow-[0_30px_80px_-20px_rgba(0,0,0,0.8)] ring-1 ring-inset ring-white/[0.04]">
          <div className="neon-gradient h-1 w-full" />
          <CardHeader className="items-center p-7 pb-2 text-center">
            <span className="neon-gradient mb-3 grid h-12 w-12 place-items-center rounded-2xl shadow-lg shadow-neon-600/40 ring-1 ring-inset ring-white/20">
              <KeyRound className="h-5 w-5 text-white" />
            </span>
            <CardTitle className="text-2xl">Choose a new password</CardTitle>
            <CardDescription>After this you are logged in, and every other device is logged out.</CardDescription>
          </CardHeader>
          <CardContent className="p-7 pt-4">
            {link.isLoading ? (
              <p className="text-center text-sm text-muted-foreground">Checking your link…</p>
            ) : invalid ? (
              <div className="flex flex-col gap-4">
                <Alert variant="destructive">
                  This reset link is invalid or has expired (links work once, for 30 minutes).
                </Alert>
                <Button asChild size="lg" variant="secondary" className="w-full">
                  <Link to="/login">Request a new link</Link>
                </Button>
              </div>
            ) : (
              <form className="flex flex-col gap-4" onSubmit={onSubmit}>
                <div className="grid gap-2">
                  <Label htmlFor="reset-password">New password</Label>
                  <Input id="reset-password" type="password" placeholder={`At least ${MIN_PASSWORD} characters`}
                    value={password} onChange={(e) => setPassword(e.target.value)}
                    autoComplete="new-password" minLength={MIN_PASSWORD} required autoFocus />
                </div>
                <div className="grid gap-2">
                  <Label htmlFor="reset-confirm">Confirm new password</Label>
                  <Input id="reset-confirm" type="password" value={confirm}
                    onChange={(e) => setConfirm(e.target.value)} autoComplete="new-password"
                    minLength={MIN_PASSWORD} required />
                </div>
                {mismatch && <Alert variant="destructive">The two passwords are not the same.</Alert>}
                {reset.error && <Alert variant="destructive">{(reset.error as Error).message}</Alert>}
                <Button size="lg" className="primary group mt-1 w-full" disabled={reset.isPending}>
                  {reset.isPending ? "Please wait…" : "Save new password"}
                  {!reset.isPending && <ArrowRight className="transition-transform group-hover:translate-x-0.5" />}
                </Button>
              </form>
            )}
          </CardContent>
        </Card>
        <p className="text-center text-xs text-muted-foreground">
          Remembered it? <Link to="/login" className="font-medium text-accent-foreground hover:underline">Log in instead</Link>
        </p>
      </div>
    </div>
  );
}
