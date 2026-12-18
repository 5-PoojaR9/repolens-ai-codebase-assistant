import { FormEvent, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ArrowRight } from "lucide-react";
import { api, needsTwoFactor } from "../api";
import { keys } from "../queries";
import { markSignedIn } from "../session";
import { checkConfirm, checkNewPassword, MIN_PASSWORD, useValidation } from "../lib/validation";
import { Logo, LogoMark } from "./brand";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "./ui/card";
import { PasswordInput } from "./ui/password-input";
import { CardNotice, useCardNotice } from "./ui/card-notice";
import { Label } from "./ui/label";


/** Route /reset-password?token=...: the page a "forgot password" link opens. */
export default function ResetPasswordScreen() {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "";
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const notice = useCardNotice(); // pop-ups for this form appear inside the card

  const link = useQuery({
    queryKey: ["reset-link", token],
    queryFn: () => api.checkResetLink(token),
    enabled: !!token,
    retry: false,
  });
  const reset = useMutation({
    mutationFn: () => api.resetPassword(token, password),
    onSuccess: (user) => {
      if (needsTwoFactor(user)) {
        // 2FA is on: the new password alone doesn't sign in. Sign in with it plus the app code.
        toast.success("Password changed", { description: "Sign in with your new password and the code from your authenticator app." });
        navigate("/login", { replace: true });
        return;
      }
      markSignedIn(false);
      toast.success("Password changed", { description: "You are signed in. Every other device was signed out." });
      qc.setQueryData(keys.me, user);
      navigate("/repos", { replace: true });
    },
    onError: (e) => notice.show({ kind: "error", title: "Could not change the password", lines: [(e as Error).message] }),
  });

  const v = useValidation({ password: checkNewPassword(password), confirm: checkConfirm(confirm, password) });

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    if (!v.validateAll({ notify: notice.show })) return; // problems show inside the card; the wrong fields turn red
    reset.mutate();
  }

  const invalid = !token || link.data?.valid === false;

  return (
    <div className="auth-page brand-backdrop flex min-h-full items-center justify-center px-4 py-10">
      <div className="w-full max-w-[400px] space-y-6">
        <Logo />
        <Card className="auth-card relative overflow-hidden border-fg/[0.14] shadow-[0_30px_80px_-20px_rgba(0,0,0,0.8)] ring-1 ring-inset ring-fg/[0.04]">
          <div className="brand-gradient h-1 w-full" />
          <CardNotice {...notice} />
          <CardHeader className="items-center px-7 pb-2 pt-12 text-center">
            <LogoMark className="mb-3 h-12 w-12" />
            <CardTitle className="text-2xl">Choose a new password</CardTitle>
            <CardDescription>You will be signed in here and signed out on every other device.</CardDescription>
          </CardHeader>
          <CardContent className="p-7 pt-4">
            {link.isLoading ? (
              <p className="text-center text-sm text-muted-foreground">Checking your link…</p>
            ) : invalid ? (
              <div className="flex flex-col gap-4">
                <Alert variant="destructive">
                  This reset link is invalid or has expired. Links can be used once, within 30 minutes.
                </Alert>
                <Button asChild size="lg" variant="secondary" className="w-full">
                  <Link to="/login">Request a new link</Link>
                </Button>
              </div>
            ) : (
              <form className="flex flex-col gap-4" onSubmit={onSubmit} noValidate>
                <div className="grid gap-2">
                  <Label htmlFor="reset-password">New password</Label>
                  <PasswordInput id="reset-password" placeholder={`At least ${MIN_PASSWORD} characters`}
                    value={password} onChange={(e) => setPassword(e.target.value)} onBlur={() => v.touch("password")}
                    autoComplete="new-password" autoFocus
                    aria-invalid={!!v.error("password")} />
                </div>
                <div className="grid gap-2">
                  <Label htmlFor="reset-confirm">Confirm new password</Label>
                  <PasswordInput id="reset-confirm" value={confirm}
                    onChange={(e) => setConfirm(e.target.value)} onBlur={() => v.touch("confirm")} autoComplete="new-password"
                    aria-invalid={!!v.error("confirm")} />
                </div>
                <Button size="lg" className="primary group mt-1 w-full" disabled={reset.isPending}>
                  {reset.isPending ? "Please wait…" : "Save new password"}
                  {!reset.isPending && <ArrowRight className="transition-transform group-hover:translate-x-0.5" />}
                </Button>
              </form>
            )}
          </CardContent>
        </Card>
        <p className="text-center text-xs text-muted-foreground">
          Remembered your password? <Link to="/login" className="font-medium text-accent-foreground hover:underline">Sign in</Link>
        </p>
      </div>
    </div>
  );
}
