import { TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";

export function AutomationsViewTabs({
  showShared,
  pointerTabInteraction,
  onPointerTabInteractionChange,
}: {
  showShared: boolean;
  pointerTabInteraction: boolean;
  onPointerTabInteractionChange: (active: boolean) => void;
}) {
  return (
    <TabsList
      variant="pill"
      aria-label="Automation views"
      // Programmatic tab focus can retain :focus-visible after a pointer click.
      onPointerDownCapture={() => onPointerTabInteractionChange(true)}
      onKeyDownCapture={() => onPointerTabInteractionChange(false)}
      onFocus={(event) => {
        // After a pointer click, Radix can leave keyboard re-entry on the container.
        if (event.target === event.currentTarget) {
          event.currentTarget
            .querySelector<HTMLButtonElement>('[role="tab"][aria-selected="true"]')
            ?.focus();
        }
      }}
      onBlurCapture={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) {
          onPointerTabInteractionChange(false);
        }
      }}
      className={cn(
        "max-w-full flex-wrap justify-start gap-1",
        pointerTabInteraction &&
          "[&_[role=tab]:focus-visible]:border-transparent [&_[role=tab]:focus-visible]:ring-0 [&_[role=tab]:focus-visible]:outline-none",
      )}
    >
      <TabsTrigger
        value="yours"
        className="mobile-touch-target h-auto flex-none px-2.5 md:h-8 md:px-3"
      >
        Your automations
      </TabsTrigger>
      {showShared && (
        <TabsTrigger
          value="shared"
          className="mobile-touch-target h-auto flex-none px-2.5 md:h-8 md:px-3"
        >
          Shared with me
        </TabsTrigger>
      )}
      <TabsTrigger
        value="templates"
        className="mobile-touch-target h-auto flex-none px-2.5 md:h-8 md:px-3"
      >
        Templates
      </TabsTrigger>
    </TabsList>
  );
}
