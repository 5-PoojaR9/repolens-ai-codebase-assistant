import { Component, ReactNode } from "react";
import { Alert } from "./ui/alert";
import { Button } from "./ui/button";

/** Shows the error instead of a blank page if any component crashes while rendering. */
export default class ErrorBoundary extends Component<
  { children: ReactNode; resetKey?: unknown },
  { error: Error | null }
> {
  state = { error: null as Error | null };

  static getDerivedStateFromError(error: Error) {
    return { error };
  }

  componentDidUpdate(prev: { resetKey?: unknown }) {
    // Selecting another repository gives the UI a fresh start.
    if (prev.resetKey !== this.props.resetKey && this.state.error) this.setState({ error: null });
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="welcome mx-auto mt-16 max-w-xl space-y-4 px-6">
        <h2 className="text-xl font-semibold">Something went wrong in the interface</h2>
        <Alert variant="destructive">{this.state.error.message}</Alert>
        <p className="text-sm text-muted-foreground">Details are in the browser console (F12).</p>
        <Button className="primary" onClick={() => window.location.reload()}>Reload</Button>
      </div>
    );
  }
}
