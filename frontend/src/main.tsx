import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Toaster } from "sonner";
import App from "./App";
import "highlight.js/styles/github.css";
import "./index.css";

/** One shared cache for all server data (repos, findings, schema, files...). */
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 5_000,
      refetchOnWindowFocus: true,
      // Retry once on network hiccups, never on "not logged in" / "not found" answers.
      retry: (failures, error) => failures < 1 && ![401, 403, 404].includes((error as { status?: number }).status ?? 0),
    },
  },
});

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
        {/* Pop-up notifications for errors and success messages (toast.error / toast.success). */}
        <Toaster position="top-center" offset={24} richColors duration={2000}
          toastOptions={{ style: { fontFamily: "Inter, system-ui, sans-serif", fontSize: "13.5px" } }} />
      </BrowserRouter>
    </QueryClientProvider>
  </React.StrictMode>,
);
