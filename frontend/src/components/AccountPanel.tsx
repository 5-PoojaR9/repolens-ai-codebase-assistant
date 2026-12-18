import { FormEvent, useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, User } from "../api";
import { keys, useHealth } from "../queries";
import { checkEmail, checkName, checkNewPassword, checkRequiredPassword, useValidation } from "../lib/validation";
import { UserAvatar } from "./brand";
import TwoFactorCard from "./TwoFactorCard";
import { Button } from "./ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "./ui/dialog";
import { Input } from "./ui/input";
import { PasswordInput } from "./ui/password-input";
import { Label } from "./ui/label";

/** Account settings: update name/email/password, two-factor authentication, or delete the account. */
export default function AccountPanel({
  open,
  user,
  onClose,
  onDeleted,
}: {
  open: boolean;
  user: User;
  onClose: () => void;
  onDeleted: () => void;
}) {
  const qc = useQueryClient();
  const [name, setName] = useState(user.name);
  const [email, setEmail] = useState(user.email);
  const [newPassword, setNewPassword] = useState("");
  const [currentPassword, setCurrentPassword] = useState("");
  const [deletePassword, setDeletePassword] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);

  const save = useMutation({
    mutationFn: () =>
      api.updateAccount({
        current_password: currentPassword,
        name: name !== user.name ? name : undefined,
        email: email !== user.email ? email : undefined,
        new_password: newPassword || undefined,
      }),
    onError: (e) => toast.error("Could not save your account", { description: (e as Error).message }),
    onSuccess: (updated) => {
      qc.setQueryData(keys.me, updated);
      const notes = [
        newPassword && "Your password was changed and other devices were signed out.",
        !updated.verified && `Next time you sign in, we'll email a code to ${updated.email} to confirm it.`,
      ].filter(Boolean).join(" ");
      toast.success("Account saved", notes ? { description: notes } : undefined);
      setCurrentPassword("");
      setNewPassword("");
    },
  });
  const remove = useMutation({
    mutationFn: () => api.deleteAccount(deletePassword),
    onSuccess: () => {
      toast.success("Your account was deleted");
      onDeleted();
    },
    onError: (e) => toast.error("Could not delete the account", { description: (e as Error).message }),
  });

  const allowedDomains = useHealth().data?.email_domains ?? [];
  const v = useValidation({
    name: checkName(name),
    // a changed email must pass the sign-up rules; the current one is left alone
    email: email.trim().toLowerCase() === user.email ? null : checkEmail(email, { allowedDomains }),
    newPassword: newPassword ? checkNewPassword(newPassword) : null, // optional
    currentPassword: checkRequiredPassword(currentPassword, "your current password to save"),
  });
  const vDelete = useValidation({ deletePassword: checkRequiredPassword(deletePassword, "your password to confirm") });

  // Fresh form every time the dialog opens.
  useEffect(() => {
    if (!open) return;
    v.reset();
    vDelete.reset();
    setName(user.name);
    setEmail(user.email);
    setNewPassword("");
    setCurrentPassword("");
    setDeletePassword("");
    setConfirmDelete(false);
    save.reset();
    remove.reset();
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps

  function onSave(e: FormEvent) {
    e.preventDefault();
    if (!v.validateAll()) return; // problems show in a pop-up; the wrong fields turn red
    save.mutate();
  }

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="modal max-w-md">
        <DialogHeader className="flex-row items-center gap-3.5 space-y-0">
          <UserAvatar name={user.name} className="h-12 w-12 text-base" />
          <div className="min-w-0">
            <DialogTitle>Account settings</DialogTitle>
            <DialogDescription className="mt-1 truncate">{user.name} · {user.email}</DialogDescription>
          </div>
        </DialogHeader>

        <form className="account-form flex flex-col gap-3.5" onSubmit={onSave} noValidate>
          <div className="grid gap-1.5">
            <Label htmlFor="acc-name">Name</Label>
            <Input id="acc-name" value={name} onChange={(e) => setName(e.target.value)} onBlur={() => v.touch("name")}
              aria-invalid={!!v.error("name")} />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="acc-email">Email</Label>
            <Input id="acc-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} onBlur={() => v.touch("email")}
              aria-invalid={!!v.error("email")} />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="acc-new-password">
              New password <span className="font-normal text-muted-foreground">(leave empty to keep it)</span>
            </Label>
            <PasswordInput id="acc-new-password" value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)} onBlur={() => v.touch("newPassword")} autoComplete="new-password"
              aria-invalid={!!v.error("newPassword")} />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="acc-current-password">
              Current password <span className="font-normal text-muted-foreground">(needed to save)</span>
            </Label>
            <PasswordInput id="acc-current-password" value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)} onBlur={() => v.touch("currentPassword")} autoComplete="current-password"
              aria-invalid={!!v.error("currentPassword")} />
          </div>
          <Button className="primary" disabled={save.isPending}>{save.isPending ? "Saving…" : "Save changes"}</Button>
        </form>

        <TwoFactorCard user={user} open={open} />

        <div className="danger-zone mt-2 space-y-2.5 rounded-xl border border-destructive/25 bg-destructive/[0.04] p-4">
          <h3 className="text-sm font-semibold text-destructive">Delete account</h3>
          {!confirmDelete ? (
            <>
              <p className="text-xs text-muted-foreground">
                Deletes your account and all your repositories, with their code index and findings. This cannot be undone.
              </p>
              <Button variant="outline" className="danger border-destructive/60 text-destructive hover:bg-destructive/10 hover:text-destructive"
                onClick={() => setConfirmDelete(true)}>
                Delete my account…
              </Button>
            </>
          ) : (
            <form className="account-form flex flex-col gap-3" noValidate
              onSubmit={(e) => { e.preventDefault(); if (vDelete.validateAll()) remove.mutate(); }}>
              <div className="grid gap-1.5">
                <Label htmlFor="acc-delete-password">Enter your password to confirm</Label>
                <PasswordInput id="acc-delete-password" value={deletePassword}
                  onChange={(e) => setDeletePassword(e.target.value)} onBlur={() => vDelete.touch("deletePassword")}
                  autoComplete="current-password"
                  aria-invalid={!!vDelete.error("deletePassword")} />
              </div>
              <div className="flex gap-2">
                <Button variant="destructive" className="danger" disabled={remove.isPending}>
                  {remove.isPending ? "Deleting…" : "Delete permanently"}
                </Button>
                <Button type="button" variant="outline" onClick={() => setConfirmDelete(false)}>Cancel</Button>
              </div>
            </form>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
