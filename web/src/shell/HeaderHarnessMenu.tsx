import { useRef, useState } from "react";
import { ChevronRightIcon, EllipsisIcon } from "lucide-react";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import { MobileHeaderButton } from "./MobileHeaderButton";
import type { HeaderHarnessEntry } from "./MobileHeaderControlsSlot";
import { MOBILE_GLASS_SURFACE } from "./mobileGlass";

/** The ⋯ menu's row naming the harness and model; picking it opens the harness menu. */
export function HeaderHarnessEntryItem({
  entry,
  className,
  onPick,
}: {
  entry: HeaderHarnessEntry;
  className?: string;
  /** Called on pick; the harness menu opens once the ⋯ menu has closed. */
  onPick: () => void;
}) {
  return (
    <DropdownMenuItem
      data-testid="header-harness-entry"
      className={className}
      disabled={entry.disabled}
      onSelect={onPick}
    >
      <span className="flex size-3.5 shrink-0 items-center justify-center">{entry.icon}</span>
      <span className="min-w-0 flex-1 truncate">{entry.label}</span>
      <ChevronRightIcon className="size-3.5 text-muted-foreground" />
    </DropdownMenuItem>
  );
}

/**
 * The phone bar's ⋯ for a page with no session, such as an agent's empty chat: its harness
 * menu lives here, as in the agent's chat, so the bar keeps its room for the agent's name.
 */
export function HeaderLandingMenu({ harnessEntry }: { harnessEntry: HeaderHarnessEntry }) {
  const [open, setOpen] = useState(false);
  const picked = useRef(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  return (
    // Non-modal, as the session's ⋯: a modal menu on a phone can't be dismissed by a tap.
    <DropdownMenu
      open={open}
      modal={false}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) picked.current = false;
      }}
    >
      <DropdownMenuTrigger asChild>
        <MobileHeaderButton
          ref={triggerRef}
          type="button"
          variant="ghost"
          size="icon"
          aria-label="Agent actions"
          data-testid="header-landing-actions"
          className="mobile-touch-target shrink-0 border-none text-muted-foreground hover:text-foreground max-md:size-11"
        >
          <EllipsisIcon className="size-5" />
        </MobileHeaderButton>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        onCloseAutoFocus={(event) => {
          if (!picked.current) return;
          picked.current = false;
          // Focus going back to ⋯ would land outside the harness menu and close it.
          event.preventDefault();
          harnessEntry.open(triggerRef.current);
        }}
        align="end"
        collisionPadding={16}
        className={cn(
          "min-w-56 w-[calc(100vw-2rem)] max-w-[calc(100vw-2rem)]",
          MOBILE_GLASS_SURFACE,
        )}
      >
        <HeaderHarnessEntryItem
          entry={harnessEntry}
          className="mobile-touch-target gap-2.5 px-2.5 py-2"
          onPick={() => {
            picked.current = true;
          }}
        />
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
