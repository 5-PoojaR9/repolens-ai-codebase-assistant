import typography from "@tailwindcss/typography";
import animate from "tailwindcss-animate";

/** Tailwind theme in the shadcn/ui style: every colour is a CSS variable (see src/index.css). */
export default {
  darkMode: ["class"],
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        border: "hsl(var(--border))",
        input: "hsl(var(--input))",
        ring: "hsl(var(--ring))",
        background: "hsl(var(--background))",
        foreground: "hsl(var(--foreground))",
        primary: { DEFAULT: "hsl(var(--primary))", foreground: "hsl(var(--primary-foreground))" },
        secondary: { DEFAULT: "hsl(var(--secondary))", foreground: "hsl(var(--secondary-foreground))" },
        destructive: { DEFAULT: "hsl(var(--destructive))", foreground: "hsl(var(--destructive-foreground))" },
        success: { DEFAULT: "hsl(var(--success))", foreground: "hsl(var(--success-foreground))" },
        warning: { DEFAULT: "hsl(var(--warning))", foreground: "hsl(var(--warning-foreground))" },
        muted: { DEFAULT: "hsl(var(--muted))", foreground: "hsl(var(--muted-foreground))" },
        accent: { DEFAULT: "hsl(var(--accent))", foreground: "hsl(var(--accent-foreground))" },
        popover: { DEFAULT: "hsl(var(--popover))", foreground: "hsl(var(--popover-foreground))" },
        card: { DEFAULT: "hsl(var(--card))", foreground: "hsl(var(--card-foreground))" },
        code: "hsl(var(--code))",
        // Theme-aware overlays: `fg` is the text colour (faint tints and hairlines: bg-fg/[0.04],
        // border-fg/10), `page` the page background (frosted panels: bg-page/70).
        fg: "hsl(var(--foreground))",
        page: "hsl(var(--background))",
        // Brand accent scale. Each theme (src/index.css, [data-theme]) sets these as RGB channels,
        // so one class like `text-brand-300` follows whichever theme the user picked.
        brand: Object.fromEntries(
          [100, 200, 300, 400, 500, 600, 700, 900].map((n) => [n, `rgb(var(--brand-${n}) / <alpha-value>)`]),
        ),

      },
      borderRadius: {
        lg: "var(--radius)",
        md: "calc(var(--radius) - 2px)",
        sm: "calc(var(--radius) - 4px)",
      },
      fontFamily: {
        sans: ["Inter", "Segoe UI", "system-ui", "sans-serif"],
        display: ["Plus Jakarta Sans", "Inter", "system-ui", "sans-serif"], // headings
        mono: ["JetBrains Mono", "Consolas", "Courier New", "monospace"],
      },
    },
  },
  plugins: [typography, animate],
};
