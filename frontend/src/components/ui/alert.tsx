import * as React from "react";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "../../lib/utils";

const alertVariants = cva("relative w-full rounded-md border px-3 py-2 text-sm [overflow-wrap:anywhere]", {
  variants: {
    variant: {
      default: "bg-card text-foreground",
      destructive: "error-box border-destructive/50 bg-destructive/10 text-red-700 dark:text-red-300",
      success: "ok-box border-success/50 bg-success/10 text-green-700 dark:text-green-300",
      warning: "border-warning/50 bg-warning/10 text-amber-700 dark:text-amber-300",
    },
  },
  defaultVariants: { variant: "default" },
});

const Alert = React.forwardRef<
  HTMLDivElement,
  React.HTMLAttributes<HTMLDivElement> & VariantProps<typeof alertVariants>
>(({ className, variant, ...props }, ref) => (
  <div ref={ref} role="alert" className={cn(alertVariants({ variant }), className)} {...props} />
));
Alert.displayName = "Alert";

export { Alert };
