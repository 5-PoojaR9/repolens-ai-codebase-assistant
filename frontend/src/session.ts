/**
 * "Keep me signed in" on the browser side.
 *
 * Without it the server gives a browser-session cookie, which should vanish when the browser
 * closes. In practice browsers often keep it: closing a tab or window does not quit Chrome/Edge
 * (they keep running in the background), and "Continue where you left off" restores session
 * cookies. So an unticked sign-in is also tied to the open tab(s): sessionStorage lives only as
 * long as the tab. A fresh visit (new tab, reopened browser) with no RepoLens tab still open
 * signs out and shows the login page. Ticked ("remember"), nothing changes: 14 days.
 */

const REMEMBER_KEY = "repolens.remember"; // localStorage: "1" = Keep me signed in was ticked
const TAB_KEY = "repolens.tab";           // sessionStorage: this tab belongs to the current sign-in
const CHANNEL = "repolens-session";

function safe<T>(fn: () => T, fallback: T): T {
  try {
    return fn();
  } catch {
    return fallback;
  }
}

const channel: BroadcastChannel | null = safe(
  () => (typeof BroadcastChannel !== "undefined" ? new BroadcastChannel(CHANNEL) : null),
  null,
);

// Answer other tabs asking "is a signed-in RepoLens tab still open?".
channel?.addEventListener("message", (e) => {
  if (e.data === "ping" && safe(() => sessionStorage.getItem(TAB_KEY) === "1", false)) channel.postMessage("pong");
});

/** Call after a successful sign in / sign up / password reset. */
export function markSignedIn(remember: boolean) {
  safe(() => localStorage.setItem(REMEMBER_KEY, remember ? "1" : "0"), undefined);
  safe(() => sessionStorage.setItem(TAB_KEY, "1"), undefined);
}

/** Call on log out. */
export function markSignedOut() {
  safe(() => localStorage.removeItem(REMEMBER_KEY), undefined);
  safe(() => sessionStorage.removeItem(TAB_KEY), undefined);
}

/**
 * True when this page load is a fresh visit to a sign-in that was NOT "kept": no tab of it is
 * open any more, so the user should see the login page.
 */
export async function shouldEndShortSession(): Promise<boolean> {
  if (safe(() => localStorage.getItem(REMEMBER_KEY) === "1", false)) return false;
  if (safe(() => sessionStorage.getItem(TAB_KEY) === "1", false)) return false; // reload of this tab
  if (channel) {
    const alive = await new Promise<boolean>((resolve) => {
      const onMsg = (e: MessageEvent) => e.data === "pong" && finish(true);
      const timer = setTimeout(() => finish(false), 250);
      function finish(v: boolean) {
        clearTimeout(timer);
        channel!.removeEventListener("message", onMsg);
        resolve(v);
      }
      channel!.addEventListener("message", onMsg);
      channel!.postMessage("ping");
    });
    if (alive) {
      safe(() => sessionStorage.setItem(TAB_KEY, "1"), undefined); // a second tab joins the sign-in
      return false;
    }
  }
  return true;
}
