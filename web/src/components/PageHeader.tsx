import { PlusIcon } from "lucide-react";
import { type ComponentPropsWithoutRef, forwardRef, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { PHONE_TAP_HEIGHT } from "@/pages/globalTasks/TaskFilterMenu";

/** The column every top-level list page centers its content in, via PageScroll. */
export const PAGE_COLUMN_MAX_WIDTH = "max-w-4xl";
/** The wider column the list pages (Tasks, Automations, Workflows) share, for roomier rows. */
export const PAGE_LIST_MAX_WIDTH = "max-w-5xl";
export const PAGE_COLUMN_PADDING = "px-4 md:px-8";

/**
 * A top-level page's title row, shared so sibling pages read as one app. The subtitle runs
 * full width under the title row, so on a phone it isn't squeezed beside the action.
 */
export function PageHeader({
  title,
  titleAccessory,
  subtitle,
  subtitleClassName,
  action,
  className,
}: {
  title: ReactNode;
  /** Sits right after the title, such as an info button. */
  titleAccessory?: ReactNode;
  subtitle?: ReactNode;
  subtitleClassName?: string;
  /** The page's primary action, at the end of the title row. */
  action?: ReactNode;
  className?: string;
}) {
  const heading = <h1 className="text-2xl font-medium">{title}</h1>;
  return (
    <div className={cn("mb-6 flex flex-col gap-1", className)} data-testid="page-header">
      <div className="flex items-center justify-between gap-4">
        {titleAccessory ? (
          <div className="flex items-center gap-1">
            {heading}
            {titleAccessory}
          </div>
        ) : (
          heading
        )}
        {action}
      </div>
      {subtitle && (
        <p className={cn("text-ui text-muted-foreground", subtitleClassName)}>{subtitle}</p>
      )}
    </div>
  );
}

/** A page's primary "New …" button: a plus icon, and a full tap height on a phone. */
export const PageHeaderNewButton = forwardRef<
  HTMLButtonElement,
  ComponentPropsWithoutRef<typeof Button>
>(function PageHeaderNewButton({ className, children, ...props }, ref) {
  return (
    <Button ref={ref} className={cn("shrink-0", PHONE_TAP_HEIGHT, className)} {...props}>
      <PlusIcon />
      {children}
    </Button>
  );
});
