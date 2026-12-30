import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { useIsMobileViewport } from "@/hooks/useIsMobileViewport";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import { cn } from "@/lib/utils";

type HeaderControlsTarget = { element: HTMLDivElement; sessionId: string | null } | null;

const MobileHeaderControlsContext = createContext<{
  target: HeaderControlsTarget;
  setTarget: (target: HeaderControlsTarget) => void;
} | null>(null);

/**
 * Slots, keyed by session (`null` for New session), where the composer's own controls render
 * outside the composer, so a choice made there is the composer's.
 */
export type SessionControlSlot = "icon" | "host" | "permission" | "harness" | "create";

type SessionControlSlots = {
  sessionId: string | null;
  slots: Partial<Record<SessionControlSlot, HTMLElement>>;
} | null;

const SessionControlSlotsContext = createContext<{
  target: SessionControlSlots;
  setSlot: (
    sessionId: string | null,
    slot: SessionControlSlot,
    element: HTMLElement | null,
  ) => void;
} | null>(null);

/** Where a page with no session title, such as an agent's empty chat, names itself on a phone. */
const MobileHeaderTitleContext = createContext<{
  target: HTMLDivElement | null;
  setTarget: (target: HTMLDivElement | null) => void;
} | null>(null);

/** Where a page with no session, such as an agent's empty chat, puts its header actions on a phone. */
const MobileHeaderActionsContext = createContext<{
  target: HTMLDivElement | null;
  setTarget: (target: HTMLDivElement | null) => void;
} | null>(null);

/** The session's harness menu, offered as one item of the header's ⋯ menu on a phone. */
export interface HeaderHarnessEntry {
  /** `null` for a page with no session yet, such as an agent's empty chat. */
  sessionId: string | null;
  /** Names the current harness and model, e.g. "Claude Code · Opus 5.5". */
  label: string;
  icon: ReactNode;
  /** Shown but can't be opened, as when there's nothing to switch to. */
  disabled?: boolean;
  /** Opens the harness menu; focus goes back to *returnFocusTo* when it closes. */
  open: (returnFocusTo?: HTMLElement | null) => void;
}

const HeaderHarnessEntryContext = createContext<{
  entry: HeaderHarnessEntry | null;
  setEntry: (update: (current: HeaderHarnessEntry | null) => HeaderHarnessEntry | null) => void;
} | null>(null);

/** How wide an agent's empty chat sets its Tasks beside the greeting, in px. */
export const AGENT_LANDING_TASKS_WIDTH_PX = 360;

/**
 * An agent's empty chat, as it offers itself to the header: there's no thread yet, so the
 * header takes the agent and its Tasks from the page.
 */
export interface HeaderLandingAgent {
  agent: OmniAgent;
  /** Whether the page shows its Tasks beside the greeting. */
  tasksOpen: boolean;
  onToggleTasks: () => void;
}

const HeaderLandingAgentContext = createContext<{
  landing: HeaderLandingAgent | null;
  setLanding: (update: (current: HeaderLandingAgent | null) => HeaderLandingAgent | null) => void;
} | null>(null);

export function MobileHeaderControlsProvider({ children }: { children: ReactNode }) {
  const [harnessEntry, setHarnessEntry] = useState<HeaderHarnessEntry | null>(null);
  const harnessValue = useMemo(
    () => ({ entry: harnessEntry, setEntry: setHarnessEntry }),
    [harnessEntry],
  );
  const [target, setTarget] = useState<HeaderControlsTarget>(null);
  const value = useMemo(() => ({ target, setTarget }), [target]);
  const [titleTarget, setTitleTarget] = useState<HTMLDivElement | null>(null);
  const titleValue = useMemo(
    () => ({ target: titleTarget, setTarget: setTitleTarget }),
    [titleTarget],
  );
  const [actionsTarget, setActionsTarget] = useState<HTMLDivElement | null>(null);
  const actionsValue = useMemo(
    () => ({ target: actionsTarget, setTarget: setActionsTarget }),
    [actionsTarget],
  );
  const [landing, setLanding] = useState<HeaderLandingAgent | null>(null);
  const landingValue = useMemo(() => ({ landing, setLanding }), [landing]);
  const [slotTarget, setSlotTarget] = useState<SessionControlSlots>(null);
  const setSlot = useCallback(
    (sessionId: string | null, slot: SessionControlSlot, element: HTMLElement | null) =>
      setSlotTarget((current) => {
        const previous = current?.sessionId === sessionId ? current.slots : {};
        if ((previous[slot] ?? null) === element) return current;
        const slots = Object.fromEntries(
          Object.entries({ ...previous, [slot]: element ?? undefined }).filter(
            ([, slotElement]) => slotElement !== undefined,
          ),
        ) as Partial<Record<SessionControlSlot, HTMLElement>>;
        return Object.keys(slots).length > 0 ? { sessionId, slots } : null;
      }),
    [],
  );
  const slotValue = useMemo(() => ({ target: slotTarget, setSlot }), [slotTarget, setSlot]);
  return (
    <MobileHeaderControlsContext.Provider value={value}>
      <SessionControlSlotsContext.Provider value={slotValue}>
        <MobileHeaderTitleContext.Provider value={titleValue}>
          <MobileHeaderActionsContext.Provider value={actionsValue}>
            <HeaderHarnessEntryContext.Provider value={harnessValue}>
              <HeaderLandingAgentContext.Provider value={landingValue}>
                {children}
              </HeaderLandingAgentContext.Provider>
            </HeaderHarnessEntryContext.Provider>
          </MobileHeaderActionsContext.Provider>
        </MobileHeaderTitleContext.Provider>
      </SessionControlSlotsContext.Provider>
    </MobileHeaderControlsContext.Provider>
  );
}

export function MobileHeaderControlsSlot({
  sessionId,
  className,
}: {
  sessionId: string | null;
  className?: string;
}) {
  const context = useContext(MobileHeaderControlsContext);
  const setTarget = context?.setTarget;
  const registerTarget = useCallback(
    (element: HTMLDivElement | null) => setTarget?.(element ? { element, sessionId } : null),
    [setTarget, sessionId],
  );
  return (
    <div
      ref={registerTarget}
      data-session-id={sessionId}
      data-testid="mobile-header-controls-slot"
      className={cn(
        "no-drag pointer-events-auto flex items-center empty:hidden max-md:gap-2",
        className,
      )}
    />
  );
}

/** Where a page without a chat names itself, such as an agent's landing before its first message. */
export function HeaderTitleSlot() {
  const setTarget = useContext(MobileHeaderTitleContext)?.setTarget;
  return (
    <div
      ref={setTarget}
      data-testid="header-title-slot"
      className="pointer-events-auto flex min-w-0 items-center pl-2 empty:hidden"
    />
  );
}

/** Renders a page's title in the header's title slot. */
export function HeaderTitlePortal({ children }: { children: ReactNode }) {
  const target = useContext(MobileHeaderTitleContext)?.target ?? null;
  return target ? createPortal(children, target) : null;
}

export function MobileHeaderActionsSlot() {
  const setTarget = useContext(MobileHeaderActionsContext)?.setTarget;
  return (
    <div
      ref={setTarget}
      data-testid="mobile-header-actions-slot"
      className="pointer-events-auto flex items-center empty:hidden"
    />
  );
}

/** Renders a page's actions in the phone header; nothing elsewhere. */
export function MobileHeaderActionsPortal({ children }: { children: ReactNode }) {
  const target = useContext(MobileHeaderActionsContext)?.target ?? null;
  const isMobile = useIsMobileViewport();
  return isMobile && target ? createPortal(children, target) : null;
}

/** A ref that offers `element` as the session's `slot` while it is mounted. */
export function useSessionControlSlotRef(
  sessionId: string | null,
  slot: SessionControlSlot,
): (element: HTMLElement | null) => void {
  const setSlot = useContext(SessionControlSlotsContext)?.setSlot;
  return useCallback(
    (element: HTMLElement | null) => setSlot?.(sessionId, slot, element),
    [setSlot, sessionId, slot],
  );
}

/** Whether the session's `slot` is offered now, for example by an open Open session menu. */
export function useSessionControlSlotOffered(
  sessionId: string | null,
  slot: SessionControlSlot,
): boolean {
  return useSessionControlSlot(sessionId, slot) !== null;
}

function useSessionControlSlot(
  sessionId: string | null,
  slot: SessionControlSlot | undefined,
): HTMLElement | null {
  const target = useContext(SessionControlSlotsContext)?.target;
  if (slot === undefined || !target || target.sessionId !== sessionId) return null;
  return target.slots[slot] ?? null;
}

/**
 * Renders a composer control where it is offered: the session's `popoverSlot` while the full
 * screen space's popover is open, the mobile header on mobile, else in place.
 */
export function MobileHeaderControlPortal({
  sessionId,
  popoverSlot,
  inPlace = true,
  children,
}: {
  sessionId: string | null;
  popoverSlot?: SessionControlSlot;
  /** False renders it only in the popover's slot, as when the composer itself is elsewhere. */
  inPlace?: boolean;
  children: ReactNode;
}) {
  const context = useContext(MobileHeaderControlsContext);
  const isMobile = useIsMobileViewport();
  const slot = useSessionControlSlot(sessionId, popoverSlot);
  if (slot) return createPortal(children, slot);
  if (!inPlace) return null;
  const target = context?.target;
  if (!isMobile || !target || target.sessionId !== sessionId) return children;
  return createPortal(children, target.element);
}

/**
 * Renders a composer control in the session's `slot` while it is offered. Otherwise it stays in
 * place, or renders nothing when it exists only for the slot (`inPlace` false).
 */
export function SessionControlPortal({
  sessionId,
  slot,
  inPlace = true,
  offered = true,
  children,
}: {
  sessionId: string | null;
  slot: SessionControlSlot;
  inPlace?: boolean;
  /** False keeps the control out of slots, e.g. for a session still being created. */
  offered?: boolean;
  children: ReactNode;
}) {
  const element = useSessionControlSlot(sessionId, offered ? slot : undefined);
  if (element) return createPortal(children, element);
  return inPlace ? children : null;
}

/** Offers *entry* to the header's ⋯ menu while mounted; `null` offers nothing. */
export function useOfferHeaderHarnessEntry(entry: HeaderHarnessEntry | null) {
  const setEntry = useContext(HeaderHarnessEntryContext)?.setEntry;
  const sessionId = entry?.sessionId ?? null;
  const label = entry?.label ?? null;
  const disabled = entry?.disabled ?? false;
  // The icon and opener are read when used, so the offer is only renewed for a new label.
  const latest = useRef(entry);
  latest.current = entry;
  useEffect(() => {
    if (!setEntry || label === null) return;
    const offered: HeaderHarnessEntry = {
      sessionId,
      label,
      disabled,
      get icon() {
        return latest.current?.icon ?? null;
      },
      open: (returnFocusTo) => latest.current?.open(returnFocusTo),
    };
    setEntry(() => offered);
    return () => setEntry((current) => (current === offered ? null : current));
  }, [setEntry, sessionId, label, disabled]);
}

/** The harness menu *sessionId*'s composer offers the header, if any. */
export function useHeaderHarnessEntry(sessionId: string | null): HeaderHarnessEntry | null {
  const entry = useContext(HeaderHarnessEntryContext)?.entry ?? null;
  return entry !== null && entry.sessionId === sessionId ? entry : null;
}

/** Offers an agent's empty chat to the header while mounted; `null` offers nothing. */
export function useOfferHeaderLandingAgent(
  agent: OmniAgent | null,
  tasksOpen: boolean,
  onToggleTasks: () => void,
) {
  const setLanding = useContext(HeaderLandingAgentContext)?.setLanding;
  const toggle = useRef(onToggleTasks);
  toggle.current = onToggleTasks;
  useEffect(() => {
    if (!setLanding || agent === null) return;
    const offered: HeaderLandingAgent = {
      agent,
      tasksOpen,
      onToggleTasks: () => toggle.current(),
    };
    setLanding(() => offered);
    return () => setLanding((current) => (current === offered ? null : current));
  }, [setLanding, agent, tasksOpen]);
}

/** The agent's empty chat the header stands in for, if one is on screen. */
export function useHeaderLandingAgent(): HeaderLandingAgent | null {
  return useContext(HeaderLandingAgentContext)?.landing ?? null;
}
