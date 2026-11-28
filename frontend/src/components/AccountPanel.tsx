import { FormEvent, useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, User } from "../api";
import { keys } from "../queries";
import { UserAvatar } from "./brand";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "./ui/dialog";
import { Input } from "./ui/input";
import { Label } from "./ui/label";

/** Account settings: update name/email/password, or delete the account. */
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
  const [saved, setSaved] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: () =>
      api.updateAccount({
        current_password: currentPassword,
        name: name !== user.name ? name : undefined,
        email: email !== user.email ? email : undefined,
        new_password: newPassword || undefined,
      }),
    onSuccess: (updated) => {
      qc.setQueryData(keys.me, updated);
      setSaved(newPassword ? "Saved. Your password was changed and other devices were logged out." : "Saved.");
      setCurrentPassword("");
      setNewPassword("");
    },
  });
  const remove = useMutation({ mutationFn: () => api.deleteAccount(deletePassword), onSuccess: onDeleted });

  // Fresh form every time the dialog opens.
  useEffect(() => {
    if (!open) return;
    setName(user.name);
    setEmail(user.email);
    setNewPassword("");
    setCurrentPassword("");
    setDeletePassword("");
    setConfirmDelete(false);
    setSaved(null);
    save.reset();
    remove.reset();
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps

  function onSave(e: FormEvent) {
    e.preventDefault();
    setSaved(null);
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

        <form className="account-form flex flex-col gap-3.5" onSubmit={onSave}>
          <div className="grid gap-1.5">
            <Label htmlFor="acc-name">Name</Label>
            <Input id="acc-name" value={name} onChange={(e) => setName(e.target.value)} required />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="acc-email">Email</Label>
            <Input id="acc-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="acc-new-password">
              New password <span className="font-normal text-muted-foreground">(leave empty to keep it)</span>
            </Label>
            <Input id="acc-new-password" type="password" value={newPassword} minLength={8}
              onChange={(e) => setNewPassword(e.target.value)} autoComplete="new-password" />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="acc-current-password">
              Current password <span className="font-normal text-muted-foreground">(needed to save)</span>
            </Label>
            <Input id="acc-current-password" type="password" value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)} autoComplete="current-password" required />
          </div>
          {saved && <Alert variant="success">{saved}</Alert>}
          {save.error && <Alert variant="destructive">{(save.error as Error).message}</Alert>}
          <Button className="primary" disabled={save.isPending}>{save.isPending ? "Saving…" : "Save changes"}</Button>
        </form>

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
            <form className="account-form flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); remove.mutate(); }}>
              <div className="grid gap-1.5">
                <Label htmlFor="acc-delete-password">Enter your password to confirm</Label>
                <Input id="acc-delete-password" type="password" value={deletePassword}
                  onChange={(e) => setDeletePassword(e.target.value)} autoComplete="current-password" required />
              </div>
              {remove.error && <Alert variant="destructive">{(remove.error as Error).message}</Alert>}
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
