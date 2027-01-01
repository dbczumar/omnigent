// Manager-only "Open internals" escape hatch. Hidden for non-Managers and
// collapsed by default so everyday users never see internal plumbing.

import { type ReactNode, useState } from "react";
import { ChevronDown, ChevronRight, SlidersHorizontal } from "lucide-react";
import { Button } from "@/components/ui/button";
import { canEditOmniAgent, type OmniAgent } from "@/lib/omniAgentsApi";
import { cn } from "@/lib/utils";

export interface AgentInternalsLinkProps {
  /** Agent whose access determines Manager visibility when `isManager` is omitted. */
  agent?: Pick<OmniAgent, "access">;
  /** Explicit Manager override; defaults to `canEditOmniAgent(agent)` when `agent` is passed. */
  isManager?: boolean;
  /** Optional destination URL for navigating directly to the internals view. */
  href?: string;
  /** Optional click handler when used as an action button or alongside disclosure. */
  onOpen?: () => void;
  /** Optional internals content, kept hidden until the Manager opens it. */
  children?: ReactNode;
  /** Label shown on the escape-hatch control. Defaults to "Open internals". */
  label?: string;
  className?: string;
}

function isSafeHref(url: string | undefined): url is string {
  if (!url) return false;
  if (url.startsWith("/") && !url.startsWith("//")) return true;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:";
  } catch {
    return false;
  }
}

export function AgentInternalsLink({
  agent,
  isManager,
  href,
  onOpen,
  children,
  label = "Open internals",
  className,
}: AgentInternalsLinkProps) {
  const [expanded, setExpanded] = useState(false);
  const allowed = isManager ?? (agent ? canEditOmniAgent(agent) : false);

  if (!allowed) return null;

  if (isSafeHref(href) && !children) {
    return (
      <a
        href={href}
        data-testid="agent-internals-link"
        onClick={onOpen}
        className={cn(
          "mobile-touch-target inline-flex min-h-[44px] items-center gap-1.5 rounded-md px-2.5 py-1.5 text-sm font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground md:min-h-0",
          className,
        )}
      >
        <SlidersHorizontal aria-hidden className="size-3.5 shrink-0" />
        <span>{label}</span>
      </a>
    );
  }

  function handleClick() {
    if (children) {
      setExpanded((current) => !current);
    }
    onOpen?.();
  }

  return (
    <div className={cn("flex flex-col items-start gap-2", className)}>
      <Button
        type="button"
        variant="ghost"
        size="sm"
        data-testid="agent-internals-link"
        aria-expanded={children ? expanded : undefined}
        className="mobile-touch-target min-h-[44px] gap-1.5 text-muted-foreground hover:text-foreground md:min-h-0"
        onClick={handleClick}
      >
        {children ? (
          expanded ? (
            <ChevronDown aria-hidden className="size-3.5 shrink-0" />
          ) : (
            <ChevronRight aria-hidden className="size-3.5 shrink-0" />
          )
        ) : (
          <SlidersHorizontal aria-hidden className="size-3.5 shrink-0" />
        )}
        <span>{label}</span>
      </Button>
      {children && expanded ? (
        <div
          data-testid="agent-internals-panel"
          className="w-full rounded-lg border border-border bg-muted/30 p-3 text-sm"
        >
          {children}
        </div>
      ) : null}
    </div>
  );
}
