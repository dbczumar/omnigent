// Top-level "Tasks" sidebar link pointing to `/inbox` (GlobalTasksPage with
// Tasks | Goals subtabs) and displaying a live "Needs you" badge count.

import { CheckSquareIcon } from "lucide-react";
import {
  cloneElement,
  forwardRef,
  isValidElement,
  type ComponentPropsWithoutRef,
  type MouseEvent,
  type ReactElement,
} from "react";

import { Button } from "@/components/ui/button";
import { useNeedsYouCount } from "@/hooks/useNeedsYouCount";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { Link } from "@/lib/routing";
import { cn } from "@/lib/utils";
import {
  SIDEBAR_ACTIVE_HIGHLIGHT,
  SIDEBAR_HOVER_HIGHLIGHT,
  SIDEBAR_ROW,
} from "@/shell/sidebarStyles";

export interface SidebarTasksLinkProps extends Omit<
  ComponentPropsWithoutRef<typeof Button>,
  "children" | "asChild"
> {
  /** Whether `/inbox` (Tasks & Goals) is currently active. */
  active: boolean;
  /** Click handler wired to close the mobile drawer on plain primary clicks. */
  onNavigate?: (event: MouseEvent<HTMLAnchorElement>) => void;
  /** Rendered instead when `factory_available` is false (e.g. legacy Inbox link). */
  fallback?: ReactElement | null;
  className?: string;
}

/**
 * Top-level sidebar navigation link for global Tasks & Goals (`/inbox`).
 * Forwards refs and Radix trigger props (`onContextMenu`, `onKeyDown`,
 * `data-state`, row focus attribute) to both the Tasks link and its fallback
 * so `PromotedNavItemMenu` context menus and focus return keep working.
 */
export const SidebarTasksLink = forwardRef<HTMLButtonElement, SidebarTasksLinkProps>(
  function SidebarTasksLink({ active, onNavigate, fallback = null, className, ...rest }, ref) {
    const serverInfo = useServerInfo();
    const factoryAvailable = serverInfo !== "loading" && serverInfo.factory_available === true;
    const needsYouCount = useNeedsYouCount(factoryAvailable);

    if (!factoryAvailable) {
      if (isValidElement<Record<string, unknown>>(fallback)) {
        return cloneElement(fallback, { ...rest, ref });
      }
      return fallback;
    }

    return (
      <Button
        ref={ref}
        asChild
        variant="ghost"
        {...rest}
        className={cn(
          SIDEBAR_ROW,
          "w-full justify-start border-0 font-normal mobile-touch-target",
          SIDEBAR_HOVER_HIGHLIGHT,
          active && SIDEBAR_ACTIVE_HIGHLIGHT,
          className,
        )}
        data-testid="sidebar-tasks-link"
      >
        <Link to="/inbox" onClick={onNavigate} componentId="sidebar.inbox">
          <CheckSquareIcon
            aria-hidden="true"
            className={cn(
              "ui-icon",
              active ? "text-[var(--sidebar-active-foreground)]" : "text-muted-foreground",
            )}
          />
          <span className="min-w-0 flex-1 truncate">Tasks</span>
          {needsYouCount > 0 ? (
            <span
              data-testid="sidebar-tasks-badge"
              aria-label={`${needsYouCount} ${needsYouCount === 1 ? "task needs" : "tasks need"} you`}
              className={cn(
                "ml-auto inline-flex min-w-5 items-center justify-center rounded-full px-1.5 py-0.5 text-[11px] font-medium tabular-nums leading-none",
                active
                  ? "bg-primary/15 text-[var(--sidebar-active-foreground)]"
                  : "bg-primary text-primary-foreground",
              )}
            >
              {needsYouCount > 99 ? "99+" : needsYouCount}
            </span>
          ) : null}
        </Link>
      </Button>
    );
  },
);
