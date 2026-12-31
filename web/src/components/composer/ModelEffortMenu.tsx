import type { ReactNode, Ref } from "react";
import * as DropdownMenuPrimitive from "radix-ui/dropdown-menu";
import {
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";
import {
  ComposerConfigSections,
  type ComposerConfigChoice,
  type ComposerConfigSection,
} from "./ComposerConfigSections";
import { HarnessPickerSubContent } from "./HarnessPicker";
import { PickerSectionHeader } from "./HarnessMenuRow";

/**
 * The model menu's own sizing: only its model list scrolls. A phone's menu holds effort,
 * models and harness on one page, so it takes the room it has rather than 40% of a short
 * screen, and is wide enough that five equal Effort columns fit "Medium" at the phone's 14px
 * text, down to a 360px screen, where the shared max width takes over.
 */
export function modelMenuContentClassName(isMobile: boolean): string {
  return cn(
    "flex flex-col overflow-y-hidden",
    isMobile && "max-h-[min(36rem,var(--radix-dropdown-menu-content-available-height))]",
    isMobile && "w-[22.5rem]",
  );
}

/**
 * Gives each model row its own Effort flyout, so a model and its effort are picked from one
 * place. Returns undefined unless the checked model's row carries a flyout; the caller then
 * keeps Effort as a top-level section.
 */
export function nestEffortsUnderModels({
  models,
  effortsFor,
  currentHint,
  submenuTestId,
}: {
  models: ComposerConfigSection;
  /** The Effort section a row's flyout lists, or undefined for a row with none. */
  effortsFor: (choice: ComposerConfigChoice) => ComposerConfigSection | undefined;
  /** Shown at the checked row's end: the effort it runs at. */
  currentHint?: string;
  submenuTestId: string;
}): ComposerConfigSection | undefined {
  let checkedNested = false;
  const choices = models.choices.map((choice) => {
    if (!choice.onSelect) return choice;
    const efforts = effortsFor(choice);
    if (!efforts) return choice;
    if (choice.checked) checkedNested = true;
    return {
      ...choice,
      // The row holds its name to one line, so its tooltip spells the name out.
      title:
        typeof choice.label === "string"
          ? [choice.label, choice.title].filter(Boolean).join(" · ")
          : choice.title,
      hint: choice.checked ? currentHint : undefined,
      submenu: (
        <HarnessPickerSubContent
          // Not the denser config menu: its rows share the height of the
          // model row it opens from.
          className="composer-agent-menu w-[13.75rem] max-w-[calc(100vw-2rem)] p-2"
          sideOffset={-4}
          data-testid={submenuTestId}
        >
          <ComposerConfigSections efforts={efforts} />
        </HarnessPickerSubContent>
      ),
    };
  });
  return checkedNested ? { ...models, choices } : undefined;
}

/**
 * The model menu's page: on a phone the effort segments on top, then the scrolling model
 * list, then the Harness row pinned below it.
 */
export function ModelMenuBody({
  effortSegments,
  listTestId,
  listRef,
  harnessRow,
  children,
}: {
  effortSegments?: ComposerConfigSection;
  listTestId: string;
  listRef?: Ref<HTMLDivElement>;
  harnessRow: ReactNode;
  children: ReactNode;
}) {
  return (
    <>
      {/* A phone sets effort in one tap from the top; the model list below it scrolls. */}
      {effortSegments && <EffortSegments section={effortSegments} />}
      {/* Only the models scroll; the Harness row stays pinned below them. */}
      <div
        ref={listRef}
        className="flex min-h-0 shrink flex-col overflow-y-auto"
        data-testid={listTestId}
      >
        {children}
      </div>
      <DropdownMenuSeparator className="shrink-0" />
      {harnessRow}
    </>
  );
}

/** The desktop Harness row: the current pick, with the others in its flyout. */
export function HarnessFlyoutRow({
  currentLabel,
  currentIcon,
  testId,
  valueTestId,
  menuTestId,
  menuClassName,
  onOpenChange,
  children,
}: {
  currentLabel: string;
  currentIcon: ReactNode;
  testId: string;
  valueTestId: string;
  menuTestId: string;
  menuClassName?: string;
  onOpenChange?: (open: boolean) => void;
  children: ReactNode;
}) {
  return (
    <DropdownMenuSub onOpenChange={onOpenChange}>
      <DropdownMenuSubTrigger
        className="mobile-touch-target min-h-8 text-13"
        data-testid={testId}
        aria-label={`Harness: ${currentLabel}`}
        textValue="Harness"
      >
        <span className="flex-1 text-muted-foreground">Harness</span>
        <span className="flex min-w-0 items-center gap-1.5" data-testid={valueTestId}>
          {currentIcon}
          <span className="truncate">{currentLabel}</span>
        </span>
      </DropdownMenuSubTrigger>
      <HarnessPickerSubContent
        className={cn("composer-agent-menu w-[15rem] max-w-[calc(100vw-2rem)] p-2", menuClassName)}
        sideOffset={-4}
        data-testid={menuTestId}
      >
        {children}
      </HarnessPickerSubContent>
    </DropdownMenuSub>
  );
}

/** The most effort levels a phone menu fits in one even row of 44px tap targets. */
const EVEN_EFFORT_ROW_MAX = 5;

/**
 * The effort levels as one segmented row, so a phone changes effort in a single tap. Each
 * segment is a menu radio item, so arrow keys reach it like any other row in the menu. Up to
 * five levels share one row evenly, as the shared segmented control's segments do; a longer
 * ladder (Pi's has seven) can't fit a phone menu in one row, so it wraps instead.
 */
export function EffortSegments({ section }: { section: ComposerConfigSection }) {
  const label = typeof section.header === "string" ? section.header : "Effort";
  const evenRow = section.choices.length <= EVEN_EFFORT_ROW_MAX;
  return (
    <div className="shrink-0 pb-1" data-testid={section.testId}>
      <PickerSectionHeader>{section.header}</PickerSectionHeader>
      <DropdownMenuPrimitive.RadioGroup
        aria-label={label}
        value={section.choices.find((choice) => choice.checked)?.key ?? ""}
        className={cn(
          "mx-1 gap-0.5 rounded-lg bg-muted p-0.5",
          evenRow ? "grid auto-cols-fr grid-flow-col" : "flex flex-wrap",
        )}
      >
        {section.choices.map((choice) => (
          <DropdownMenuPrimitive.RadioItem
            key={choice.key}
            value={choice.key}
            disabled={choice.disabled}
            data-testid={choice.testId}
            {...choice.data}
            // Keep the menu open, and save even a level that is only checked as the model's
            // default, as the desktop Effort list does.
            onSelect={(event) => {
              event.preventDefault();
              choice.onSelect?.();
            }}
            className={cn(
              "mobile-touch-target flex min-h-8 cursor-pointer items-center justify-center rounded-md text-xs text-muted-foreground outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring data-[disabled]:cursor-default data-[disabled]:opacity-50 data-[highlighted]:text-foreground",
              // Equal columns share the fixed width, so side padding would only squeeze the label.
              evenRow ? "px-0" : "min-w-fit flex-1 px-1.5",
              choice.checked && "bg-background text-foreground shadow-sm ring-1 ring-border",
            )}
          >
            {choice.label}
          </DropdownMenuPrimitive.RadioItem>
        ))}
      </DropdownMenuPrimitive.RadioGroup>
    </div>
  );
}
