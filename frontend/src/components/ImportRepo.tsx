import { useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMutation } from "@tanstack/react-query";
import { toast } from "sonner";
import { FileArchive, Github, Loader2, Upload } from "lucide-react";
import { api, Repo } from "../api";
import { useRefresh } from "../queries";
import { repoPath } from "../routes";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { checkBranch, checkGithubUrl, useValidation } from "../lib/validation";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "./ui/tabs";

/** Import a repository from GitHub or a ZIP file (home page). Opens it once the import starts. */
export default function ImportRepo() {
  const navigate = useNavigate();
  const refresh = useRefresh();
  const [url, setUrl] = useState("");
  const [branch, setBranch] = useState("");
  const [fileName, setFileName] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const v = useValidation({ url: checkGithubUrl(url), branch: checkBranch(branch) });

  const add = useMutation({
    mutationFn: (action: () => Promise<Repo>) => action(),
    onSuccess: (repo) => {
      refresh.repos();
      toast.success(`Importing ${repo.name}`, { description: "Indexing has started. This takes a minute for most projects." });
      navigate(repoPath(repo.id));
    },
    onError: (e) => toast.error("Import failed", { description: (e as Error).message }),
  });

  /** Upload as soon as a file is picked or dropped (no second click needed). */
  function uploadFile(file: File | undefined) {
    add.reset();
    if (fileRef.current) fileRef.current.value = ""; // so picking the same file again still triggers
    if (!file) return;
    if (!file.name.toLowerCase().endsWith(".zip")) {
      toast.error(`"${file.name}" is not a .zip file`, { description: "Zip your project folder first: right-click it → Send to → Compressed (zipped) folder." });
      return;
    }
    setFileName(file.name);
    add.mutate(() => api.uploadZip(file));
  }

  return (
    <section className="add-repo glass edge-light rounded-2xl px-5 py-4">
      {/* One compact row: title | ZIP / GitHub switch | drop area or GitHub form | button. */}
      <Tabs defaultValue="zip" className="flex flex-col gap-3 lg:flex-row lg:items-center lg:gap-5">
        <div className="shrink-0">
          <h2 className="text-lg font-medium leading-tight">Import a repository</h2>
          <p className="text-xs text-muted-foreground">ZIP archive or public GitHub link</p>
        </div>
        <TabsList className="tabs h-9 shrink-0 self-start lg:self-auto">
          <TabsTrigger value="zip" className="px-3 text-[13px]"><Upload className="mr-1.5 h-3.5 w-3.5" />ZIP</TabsTrigger>
          <TabsTrigger value="github" className="px-3 text-[13px]"><Github className="mr-1.5 h-3.5 w-3.5" />GitHub</TabsTrigger>
        </TabsList>

        <TabsContent value="zip" className="mt-0 min-w-0 flex-1 data-[state=inactive]:hidden">
          <div className="flex flex-col gap-2 sm:flex-row">
            <label
              htmlFor="repo-zip"
              onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
              onDragLeave={() => setDragging(false)}
              onDrop={(e) => { e.preventDefault(); setDragging(false); uploadFile(e.dataTransfer.files?.[0]); }}
              className={cn(
                "zip-drop flex h-10 min-w-0 flex-1 cursor-pointer items-center justify-center gap-2 rounded-lg border border-dashed border-fg/15 bg-page/70 px-3 text-center transition-colors hover:border-primary/50 hover:bg-primary/5",
                dragging && "border-primary/70 bg-primary/10",
                add.isPending && "pointer-events-none opacity-60",
              )}
            >
              {add.isPending ? <Loader2 className="h-4 w-4 shrink-0 animate-spin text-brand-600" /> : <FileArchive className="h-4 w-4 shrink-0 text-brand-600" />}
              <span className="truncate text-[13px]">
                {add.isPending ? `Uploading ${fileName ?? ""}…` : <>Drop a <strong className="font-medium">.zip</strong> here or click to browse <span className="text-muted-foreground">· up to 100 MB</span></>}
              </span>
            </label>
            <input id="repo-zip" ref={fileRef} type="file" accept=".zip,application/zip" className="sr-only"
              onChange={(e) => uploadFile(e.target.files?.[0])} />
            <Button className="primary h-10 shrink-0" disabled={add.isPending} onClick={() => fileRef.current?.click()}>
              {add.isPending ? <><Loader2 className="animate-spin" />Uploading…</> : <><Upload />Choose ZIP & upload</>}
            </Button>
          </div>
        </TabsContent>

        <TabsContent value="github" className="mt-0 min-w-0 flex-1 data-[state=inactive]:hidden">
          <form
            className="flex flex-col gap-2 sm:flex-row sm:items-start"
            noValidate
            onSubmit={(e) => {
              e.preventDefault();
              if (v.validateAll()) add.mutate(() => api.addGithub(url.trim(), branch.trim()));
            }}
          >
            <div className="grid gap-1 sm:flex-[3]">
              <Input id="repo-url" className="h-10" placeholder="https://github.com/owner/repo" value={url}
                onChange={(e) => setUrl(e.target.value)} onBlur={() => url && v.touch("url")}
                aria-invalid={!!v.error("url")} />
            </div>
            <div className="grid gap-1 sm:flex-1">
              <Input id="repo-branch" className="h-10" placeholder="Branch (optional)" value={branch}
                onChange={(e) => setBranch(e.target.value)} onBlur={() => v.touch("branch")}
                aria-invalid={!!v.error("branch")} />
            </div>
            <Button className="primary h-10 shrink-0" disabled={add.isPending}>
              {add.isPending ? <><Loader2 className="animate-spin" />Adding…</> : <><Github />Import</>}
            </Button>
          </form>
        </TabsContent>
      </Tabs>
    </section>
  );
}
