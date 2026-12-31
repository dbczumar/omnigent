import { type KeyboardEvent, type ReactNode, useLayoutEffect, useRef, useState } from "react";
import { CheckIcon, ChevronRightIcon } from "lucide-react";
import {
  DropdownMenuCheckboxItem,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { type NativeModelLabelFields, nativeModelLabel } from "@/lib/composerModelLabel";
import {
  MODEL_CATALOG_BROWSE_MIN,
  groupByModelCreator,
  matchesModelSearch,
  modelCreator,
} from "@/lib/modelCreators";
import { cn } from "@/lib/utils";
import { PickerSectionHeader } from "./HarnessMenuRow";

/** One checkbox row in a Models or Effort section. */
export interface ComposerConfigChoice {
  key: string;
  label: ReactNode;
  checked: boolean;
  disabled?: boolean;
  // Omitted for a static, non-selectable row (e.g. the disabled "(current)"
  // model). When present it drives the checkbox's change handler.
  onSelect?: () => void;
  testId?: string;
  title?: string;
  className?: string;
  // Extra data-* attributes (e.g. data-model-id / data-effort-level).
  data?: Record<string, string | undefined>;
  // The catalog row a model choice selects. Long catalogs search and group by
  // its creator; rows without one (Default, "(current)") stay ungrouped.
  modelOption?: NativeModelLabelFields;
  // Muted text shown at the row's end, e.g. a model's current effort.
  hint?: ReactNode;
  // A flyout opened from this row (e.g. a model's Effort levels). The row stays
  // one click to select; hovering or ArrowRight opens the flyout.
  submenu?: ReactNode;
}

/** A single labeled section (Models or Effort) of the harness config menu. */
export interface ComposerConfigSection {
  testId: string;
  header: ReactNode;
  // Rendered between the header and the choices, e.g. a provider label or a
  // loading/empty note. Page-local because it varies per surface.
  leading?: ReactNode;
  choices: ComposerConfigChoice[];
}

function ChoiceWithSubmenu({ choice }: { choice: ComposerConfigChoice }) {
  return (
    <DropdownMenuSub>
      <DropdownMenuSubTrigger
        disabled={choice.disabled}
        onClick={() => {
          if (!choice.disabled) choice.onSelect?.();
        }}
        // Radix opens the flyout on Enter/Space; keep those as "pick this row",
        // like the checkbox items, and leave ArrowRight to open the flyout.
        onKeyDown={(event) => {
          if (event.key !== "Enter" && event.key !== " ") return;
          event.preventDefault();
          if (!choice.disabled) choice.onSelect?.();
        }}
        // Still a checkable choice for assistive tech, as the plain rows are.
        role="menuitemcheckbox"
        aria-checked={choice.checked}
        data-testid={choice.testId}
        data-active={choice.checked ? "true" : undefined}
        title={choice.title}
        className={cn(
          "mobile-touch-target text-13 data-disabled:pointer-events-none data-disabled:opacity-50",
          choice.className,
          // Beside its hint, check and chevron a long name would wrap and break the
          // menu's row grid, so it stays one line; the row's title has the full name.
          "whitespace-nowrap",
        )}
        {...choice.data}
      >
        <span className="min-w-0 flex-1 truncate">{choice.label}</span>
        {choice.hint != null ? (
          // The hint (the active model's effort) marks the row, so a check would only
          // take the room its name needs.
          <span className="shrink-0 text-xs text-muted-foreground">{choice.hint}</span>
        ) : (
          <CheckIcon className={cn("size-4", !choice.checked && "invisible")} aria-hidden="true" />
        )}
      </DropdownMenuSubTrigger>
      {choice.submenu}
    </DropdownMenuSub>
  );
}

function ConfigChoices({ choices }: { choices: readonly ComposerConfigChoice[] }) {
  return (
    <>
      {choices.map((choice) =>
        choice.submenu ? (
          <ChoiceWithSubmenu key={choice.key} choice={choice} />
        ) : (
          <DropdownMenuCheckboxItem
            key={choice.key}
            checked={choice.checked}
            disabled={choice.disabled}
            onSelect={(event) => event.preventDefault()}
            onCheckedChange={choice.onSelect ? () => choice.onSelect?.() : undefined}
            data-testid={choice.testId}
            title={choice.title}
            className={cn("mobile-touch-target", choice.className)}
            {...choice.data}
          >
            {choice.label}
          </DropdownMenuCheckboxItem>
        ),
      )}
    </>
  );
}

type ModelChoice = ComposerConfigChoice & { modelOption: NativeModelLabelFields };

const choiceLabel = (choice: ModelChoice) =>
  typeof choice.label === "string" ? choice.label : nativeModelLabel(choice.modelOption);

const enabledMenuItems = (root: HTMLElement | null) =>
  Array.from(root?.querySelectorAll<HTMLElement>('[role^="menuitem"]:not([data-disabled])') ?? []);

/** Append the serving host (`amazon-bedrock` in `amazon-bedrock/...`) to rows that share a label. */
function withHostsForSharedLabels(choices: readonly ComposerConfigChoice[]) {
  const labelCounts = new Map<string, number>();
  for (const choice of choices) {
    if (!choice.modelOption) continue;
    const label = choiceLabel(choice as ModelChoice);
    labelCounts.set(label, (labelCounts.get(label) ?? 0) + 1);
  }
  return choices.map((choice) => {
    const id = choice.modelOption?.id;
    if (!id?.includes("/") || labelCounts.get(choiceLabel(choice as ModelChoice))! < 2) {
      return choice;
    }
    return {
      ...choice,
      label: (
        <span className="flex min-w-0 items-baseline gap-1.5">
          <span className="min-w-0">{choice.label}</span>{" "}
          <span className="shrink-0 text-xs text-muted-foreground">{id.split("/")[0]}</span>
        </span>
      ),
    };
  });
}

function GroupHeading({ label, count }: { label: string; count: number }) {
  return (
    <>
      <span className="min-w-0 flex-1 truncate">{label}</span>
      <span className="text-xs font-normal text-muted-foreground tabular-nums">{count}</span>
    </>
  );
}

/**
 * Scrolls the list alone to a row. scrollIntoView would also scroll the menu, which on a
 * short phone menu pushes the search box above the menu's top edge.
 */
function revealWithinList(list: HTMLElement, row: HTMLElement) {
  const rowTop =
    row.getBoundingClientRect().top - list.getBoundingClientRect().top + list.scrollTop;
  const rowBottom = rowTop + row.offsetHeight;
  if (rowTop < list.scrollTop) list.scrollTop = rowTop;
  else if (rowBottom > list.scrollTop + list.clientHeight)
    list.scrollTop = rowBottom - list.clientHeight;
}

/**
 * Model rows with search and collapsible creator groups once the catalog is
 * long. The selected model's group starts expanded and scrolled into view; a
 * search shows every match regardless of collapse state. Same-named rows from
 * different hosts show the host so they stay distinguishable.
 */
function ModelCatalogChoices({
  testId,
  choices,
}: {
  testId: string;
  choices: readonly ComposerConfigChoice[];
}) {
  const [query, setQuery] = useState("");
  // Creator ids the user has expanded; null until the first toggle so the
  // selected group follows a catalog that loads after the menu opens.
  const [expanded, setExpanded] = useState<ReadonlySet<string> | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const revealedSelection = useRef(false);
  useLayoutEffect(() => {
    if (revealedSelection.current) return;
    const list = listRef.current;
    const selected = list?.querySelector<HTMLElement>(
      '[aria-checked="true"], [data-active="true"]',
    );
    if (!list || !selected) return;
    revealedSelection.current = true;
    const reveal = () => revealWithinList(list, selected);
    reveal();
    // The menu's height cap applies only once Radix has positioned it.
    requestAnimationFrame(() => requestAnimationFrame(reveal));
  });
  useLayoutEffect(() => {
    // A list scrolled while browsing could otherwise hide the first matches.
    if (!query.trim()) return;
    const list = listRef.current;
    const first = list?.querySelector<HTMLElement>(
      '[role^="menuitem"], [data-model-group-heading]',
    );
    if (list && first) revealWithinList(list, first);
  }, [query]);
  const displayed = withHostsForSharedLabels(choices);
  const rows = displayed.filter((choice): choice is ModelChoice => !!choice.modelOption);
  if (rows.length < MODEL_CATALOG_BROWSE_MIN) {
    return (
      <div ref={listRef} data-model-list="" className="min-h-0 overflow-y-auto overscroll-contain">
        <ConfigChoices choices={displayed} />
      </div>
    );
  }
  const firstModel = displayed.findIndex((choice) => choice.modelOption);
  const leadingRows = displayed.slice(0, firstModel);
  const trailingRows = displayed.slice(firstModel).filter((choice) => !choice.modelOption);
  const term = query.trim();
  const matches = term
    ? rows.filter((row) => matchesModelSearch(row.modelOption, choiceLabel(row), term))
    : rows;
  const grouped = groupByModelCreator(rows, (row) => row.modelOption).length > 1;
  const open =
    expanded ??
    new Set(rows.filter((row) => row.checked).map((row) => modelCreator(row.modelOption).id));
  const toggle = (creatorId: string) => {
    const next = new Set(open);
    if (!next.delete(creatorId)) next.add(creatorId);
    setExpanded(next);
  };
  const onSearchKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    // Typed characters must not reach the menu's typeahead; Tab stays trapped.
    if (event.key !== "Tab") event.stopPropagation();
    if (event.key === "ArrowDown") {
      event.preventDefault();
      enabledMenuItems(listRef.current)[0]?.focus();
    }
  };
  return (
    <>
      <div className="shrink-0 py-1">
        <Input
          ref={searchRef}
          className="mobile-touch-target"
          aria-label="Search models"
          placeholder="Search models…"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={onSearchKeyDown}
          data-testid={`${testId}-search`}
        />
      </div>
      <div
        ref={listRef}
        data-model-list=""
        className="min-h-0 overflow-y-auto"
        onKeyDownCapture={(event) => {
          if (event.key !== "ArrowUp" || event.target !== enabledMenuItems(listRef.current)[0])
            return;
          event.preventDefault();
          event.stopPropagation();
          searchRef.current?.focus();
        }}
      >
        <ConfigChoices choices={leadingRows} />
        {grouped ? (
          groupByModelCreator(matches, (row) => row.modelOption).map(({ creator, items }) => {
            const expandedGroup = term !== "" || open.has(creator.id);
            return (
              <div
                key={creator.id}
                role="group"
                aria-label={creator.label}
                data-testid={`${testId}-group-${creator.id}`}
              >
                {term ? (
                  <div
                    data-model-group-heading=""
                    className="flex min-h-8 items-center gap-1.5 px-2 text-xs leading-5 text-muted-foreground"
                  >
                    <GroupHeading label={creator.label} count={items.length} />
                  </div>
                ) : (
                  <DropdownMenuItem
                    aria-expanded={expandedGroup}
                    textValue={creator.label}
                    onSelect={(event) => {
                      event.preventDefault();
                      toggle(creator.id);
                    }}
                    className="mobile-touch-target min-h-8 text-13 font-medium"
                  >
                    <ChevronRightIcon
                      aria-hidden="true"
                      className={cn("size-3.5 transition-transform", expandedGroup && "rotate-90")}
                    />
                    <GroupHeading label={creator.label} count={items.length} />
                  </DropdownMenuItem>
                )}
                {expandedGroup && (
                  // The chevron plus the menu-item gap, so row names line up with the label.
                  <div className="pl-5.5">
                    <ConfigChoices choices={items} />
                  </div>
                )}
              </div>
            );
          })
        ) : (
          <ConfigChoices choices={matches} />
        )}
        {term && matches.length === 0 && (
          <div className="px-2 py-1 text-xs text-muted-foreground" role="status">
            No matching models
          </div>
        )}
        <ConfigChoices choices={trailingRows} />
      </div>
    </>
  );
}

/**
 * A models section that other sections share a menu with. A catalog keeps its heading,
 * search and first rows (four 44px rows on phones, about three 32px rows on desktop's
 * shorter menu) however the menu is squeezed, so its list scrolls instead of collapsing;
 * a short list never shrinks, and the menu's scroller takes it.
 */
function modelSectionClassName(browsable: boolean, section: ComposerConfigSection) {
  if (!browsable) return "shrink-0";
  const modelRows = section.choices.filter((choice) => choice.modelOption).length;
  return modelRows >= MODEL_CATALOG_BROWSE_MIN
    ? "flex min-h-40 max-md:min-h-64 flex-col"
    : "flex shrink-0 flex-col";
}

/**
 * The shared Models + Effort menu sections rendered inside both harness pickers
 * — the in-session composer (ChatPage) and the landing dialog (NewChatDialog).
 *
 * Each page supplies the option data, labels, callbacks, and any loading slot;
 * the section structure (header, separator, checkbox rows, model search and
 * creator groups) lives here so the surfaces render the same composed menu
 * instead of drifting into separate page-local copies. Pass a section as
 * undefined to omit it; `browseModels={false}` renders the model rows flat.
 */
export function ComposerConfigSections({
  sdk,
  models,
  efforts,
  extra,
  browseModels = true,
}: {
  sdk?: ComposerConfigSection;
  models?: ComposerConfigSection;
  efforts?: ComposerConfigSection;
  // Additional sections rendered after Models/Effort — e.g. Devin Fusion's
  // Lead / Effort / Sidekick selectors. Each gets its own separator + header.
  extra?: readonly ComposerConfigSection[];
  browseModels?: boolean;
}) {
  const sections = [
    ...(sdk ? [sdk] : []),
    ...(models ? [models] : []),
    ...(efforts ? [efforts] : []),
    ...(extra ?? []),
  ];
  return (
    <>
      {sections.map((section, index) => (
        <div
          key={section.testId}
          data-testid={section.testId}
          data-model-section={section === models && browseModels ? "" : undefined}
          className={modelSectionClassName(section === models && browseModels, section)}
        >
          {index > 0 && <DropdownMenuSeparator />}
          <PickerSectionHeader className="shrink-0">{section.header}</PickerSectionHeader>
          {section.leading}
          {section === models && browseModels ? (
            <ModelCatalogChoices testId={section.testId} choices={section.choices} />
          ) : (
            <ConfigChoices choices={section.choices} />
          )}
        </div>
      ))}
    </>
  );
}
