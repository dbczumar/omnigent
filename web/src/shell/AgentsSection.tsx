import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArchiveIcon,
  ArrowUpDownIcon,
  ArrowUpToLineIcon,
  ChevronRightIcon,
  LinkIcon,
  MoreHorizontalIcon,
  PencilIcon,
  PlusIcon,
  SlidersHorizontalIcon,
  SmilePlusIcon,
  Trash2Icon,
  UserPlusIcon,
} from "lucide-react";
import {
  arrayMove,
  SortableContext,
  useSortable,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import { AgentHoverCard } from "@/components/omniAgents/AgentHoverCard";
import { RunningDot } from "@/components/RunningDot";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useSaveOmniAgentOrder } from "@/hooks/useOmniAgentOrder";
import { useLocation, useNavigate, useParams, useRebasePath } from "@/lib/routing";
import { useOmniAgentThreadId } from "@/hooks/useIsOmniAgentThread";
import { useOmniAgentsWorking } from "@/hooks/useOmniAgentsWorking";
import { useAgentsWithRunningAutomation } from "@/shell/agentTasks/useAgentAutomationRuns";
import { cn } from "@/lib/utils";
import {
  NEW_AGENT_CHAT_PATH,
  OMNI_AGENTS_QUERY_KEY,
  canChatWithOmniAgent,
  agentDestination,
  canEditOmniAgent,
  ownsOmniAgent,
  getOmniAgentThread,
  listOmniAgents,
  omniAgentSettingsPath,
  promoteOmniAgent,
  type OmniAgent,
} from "@/lib/omniAgentsApi";
import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { AgentIconPalette, useChangeAgentIcon } from "@/components/omniAgents/AgentIconPalette";
import { Popover, PopoverAnchor, PopoverContent } from "@/components/ui/popover";
import { AttentionCount } from "@/projectHome/FactoryAttentionBadges";
import { AgentShareForm } from "@/projectHome/FactoryShareDialog";
import { getTicket, getTicketByNumber } from "@/lib/factoryApi";
import { openAgentTask } from "@/pages/globalTasks/openGlobalTask";
import { TASK_LINK_PARAM } from "./agentTasks/useTaskLinkFocus";
import { copyLinkWithToast } from "./copyLinkWithToast";
import { DeleteAgentDialog } from "./DeleteAgentDialog";
import { RenameAgentDialog } from "./RenameAgentDialog";
import { useArchiveAgent } from "./useArchiveAgent";
import {
  PROJECT_MOVE_DESTINATIONS,
  PROJECT_MOVE_MENU_LABELS,
  type ProjectMoveDestination,
} from "./projectCommands/ordering";
import {
  SIDEBAR_ACTIVE_HIGHLIGHT,
  SIDEBAR_HOVER_HIGHLIGHT,
  SIDEBAR_PHONE_MENU,
  SIDEBAR_ROW,
} from "./sidebarStyles";

/**
 * Top-level agents listed before "Show more". Omni, the open agent, and any agent that is
 * working or new are listed past it, so the rows that need attention never hide.
 */
const AGENTS_LIST_CAP = 8;

/** The sidebar's drag id for an agent row; the sidebar's DndContext routes these drops. */
export const agentOrderDragId = (agentId: string) => `agent-order:${agentId}`;

/** What an agent row's drag carries, so the sidebar can hand the drop back here. */
export interface AgentOrderDragData {
  type: "agent-order";
  name: string;
  dropOn: (overAgentId: string) => void;
}

function AgentIcon({ agent }: { agent: OmniAgent }) {
  return <AgentAvatar icon={agent.icon} builtin={agent.builtin} size={16} className="size-4" />;
}

/**
 * Top-level agents in list order, each with every agent nested under it. An agent
 * made by a nested agent sits under the same top-level agent, so the nav stays one
 * level deep; a missing or looping creator puts the agent at the top level.
 */
export function nestAgents(agents: OmniAgent[]): { agent: OmniAgent; children: OmniAgent[] }[] {
  const byId = new Map(agents.map((a) => [a.id, a]));
  const rootOf = (agent: OmniAgent): string => {
    const seen = new Set<string>([agent.id]);
    let current = agent;
    while (current.parent_id && byId.has(current.parent_id) && !seen.has(current.parent_id)) {
      current = byId.get(current.parent_id)!;
      seen.add(current.id);
    }
    return current.id;
  };
  const children = new Map<string, OmniAgent[]>();
  const roots: OmniAgent[] = [];
  for (const agent of agents) {
    const root = rootOf(agent);
    if (root === agent.id) roots.push(agent);
    else children.set(root, [...(children.get(root) ?? []), agent]);
  }
  return roots.map((agent) => ({ agent, children: children.get(agent.id) ?? [] }));
}

/**
 * Omni first, then the viewer's agents, then those shared with them; a click opens
 * the viewer's own thread with the agent.
 *
 * `onNavigate` runs after each page change it makes, so a phone's drawer can close.
 */
export function AgentsSection({ onNavigate }: { onNavigate?: () => void } = {}) {
  const routerNavigate = useNavigate();
  const navigate = (to: string) => {
    routerNavigate(to);
    onNavigate?.();
  };
  const [collapsed, setCollapsed] = useState(false);
  const [deleting, setDeleting] = useState<OmniAgent | null>(null);
  const [sharing, setSharing] = useState<OmniAgent | null>(null);
  const [renaming, setRenaming] = useState<OmniAgent | null>(null);
  // Creators the viewer expanded or collapsed by hand; otherwise a creator is open
  // only while one of its agents is still new.
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [showAllAgents, setShowAllAgents] = useState(false);
  // The agent the viewer last moved stays listed, so moving it past the cap doesn't hide it.
  const [movedAgentId, setMovedAgentId] = useState<string | null>(null);
  const queryClient = useQueryClient();
  const { data: listed = [] } = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    staleTime: 30_000,
  });
  // A warm start is a New agent page's, still being typed; it's listed once sent.
  const agents = useMemo(() => listed.filter((agent) => !agent.warm), [listed]);
  const {
    agentWorking: taskWorking,
    agentNeedsYou,
    agentNeedsYouForTap,
    questionsWaiting,
  } = useOmniAgentsWorking({
    enabled: agents.length > 0,
  });
  // An agent spins while a turn or task is in hand, or one of its automations' runs is going.
  const automationRunning = useAgentsWithRunningAutomation(agents);
  const agentWorking = (agentId: string) => taskWorking(agentId) || automationRunning.has(agentId);
  const { conversationId: activeConversationId } = useParams<{ conversationId: string }>();
  const threadAgentId = useOmniAgentThreadId(activeConversationId ?? null);
  // Before its thread exists an agent's page is the new chat in its project (see
  // agentDestination), and that is its page too.
  const location = useLocation();
  const home = useRebasePath()("/");
  const landing =
    !activeConversationId && (location.pathname === home || `${location.pathname}/` === home)
      ? new URLSearchParams(location.search)
      : null;
  // A shared agent's page names it by id, since its name may match one of the viewer's;
  // the page honors the id only for a shared agent they can chat with (NewChatDialog).
  const landingAgentId = landing?.get("agent") ?? null;
  const landingProject = landing?.get("project") ?? null;
  const landingSharedAgent = landingAgentId
    ? agents.find(
        (agent) => agent.shared && agent.id === landingAgentId && canChatWithOmniAgent(agent),
      )
    : undefined;
  const activeAgentId =
    threadAgentId ??
    (landingSharedAgent
      ? landingSharedAgent.id
      : landingProject
        ? (agents.find((agent) => !agent.shared && agent.name === landingProject)?.id ?? null)
        : null);

  // Only the latest tap navigates: one waiting on a slow first answer must not override a
  // later tap, or a page the viewer opened meanwhile.
  const latestTap = useRef(0);
  useEffect(() => {
    latestTap.current += 1;
  }, [location.key]);
  useEffect(
    () => () => {
      latestTap.current += 1;
    },
    [],
  );

  const open = async (agent: OmniAgent) => {
    const tap = ++latestTap.current;
    // Its oldest task waiting on the viewer opens as a Tasks page row does: in the task's own
    // chat, else their thread, else the new chat that starts one. Once per click, so closing
    // the panel afterwards stays closed.
    const waitingTasks = await agentNeedsYouForTap(agent.id);
    if (tap !== latestTap.current) return;
    const oldestWaiting = waitingTasks[0];
    if (oldestWaiting !== undefined && canChatWithOmniAgent(agent)) {
      try {
        const found = await getTicketByNumber(agent.project_id, `T-${oldestWaiting}`);
        const ticket = await getTicket(agent.project_id, found.id);
        if (agent.is_new) void queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY });
        await openAgentTask(
          { id: agent.id, name: agent.name },
          {
            projectId: agent.project_id,
            ticketId: found.id,
            number: found.number,
            title: ticket.title,
          },
          navigate,
        );
        return;
      } catch {
        // The task can't be read: open the agent as usual, naming the task in the link.
      }
    }
    let conversationId: string | null = null;
    try {
      conversationId = (await getOmniAgentThread(agent.id)).conversation_id;
    } catch {
      // No thread to show; a new chat in the agent's project starts one.
    }
    if (agent.is_new) void queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY });
    // A Viewer can't start a chat with it, so without a thread they get its page.
    if (conversationId === null && !canChatWithOmniAgent(agent)) {
      navigate(omniAgentSettingsPath(agent.id));
      return;
    }
    const waiting = conversationId ? waitingTasks[0] : undefined;
    navigate(
      waiting === undefined
        ? agentDestination(agent, conversationId)
        : `${agentDestination(agent, conversationId)}?${TASK_LINK_PARAM}=T-${waiting}`,
    );
  };

  const promote = async (agent: OmniAgent) => {
    await promoteOmniAgent(agent.id);
    await queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY });
  };

  const { archive } = useArchiveAgent();
  // Archiving is undoable, like a session's; deleting for good is the owner's alone.
  const rowActions = (agent: OmniAgent) => ({
    onArchive: canEditOmniAgent(agent) ? () => void archive(agent) : undefined,
    onDelete: ownsOmniAgent(agent) ? () => setDeleting(agent) : undefined,
  });

  const tree = nestAgents(agents.filter((agent) => !agent.shared));
  const shared = agents.filter((agent) => agent.shared);
  // The viewer's top-level agents reorder like projects; Omni stays first.
  const saveOrder = useSaveOmniAgentOrder();
  const ordered = tree.map(({ agent }) => agent).filter((agent) => agent.builtin !== "omni");
  const reorder = (from: number, to: number) => {
    if (saveOrder.isPending || from < 0 || to < 0 || to >= ordered.length || from === to) return;
    setMovedAgentId(ordered[from].id);
    saveOrder.mutate(arrayMove(ordered, from, to));
  };
  const indexOf = (agentId: string) => ordered.findIndex((agent) => agent.id === agentId);
  const move = (agentId: string, destination: ProjectMoveDestination) => {
    const from = indexOf(agentId);
    reorder(
      from,
      destination === "top"
        ? 0
        : destination === "bottom"
          ? ordered.length - 1
          : destination === "up"
            ? from - 1
            : from + 1,
    );
  };

  // Capping only trims what renders: `ordered` stays whole, so a reorder keeps hidden agents' places.
  const isAlwaysListed = ({ agent, children }: (typeof tree)[number]) =>
    agent.builtin === "omni" ||
    agent.id === movedAgentId ||
    [agent, ...children].some(
      (a) =>
        a.id === activeAgentId || a.is_new || agentWorking(a.id) || agentNeedsYou(a.id).length > 0,
    );
  const listedTree = showAllAgents
    ? tree
    : tree.filter((node, i) => i < AGENTS_LIST_CAP || isAlwaysListed(node));
  const hiddenAgentCount = tree.length - listedTree.length;
  const listedIds = new Set(listedTree.map(({ agent }) => agent.id));

  return (
    <section data-testid="sidebar-agents">
      <div className="group/header relative flex items-center">
        <button
          type="button"
          aria-expanded={!collapsed}
          onClick={() => setCollapsed((c) => !c)}
          className="group mobile-touch-target flex h-7 w-full items-center gap-1 border-0 pr-0 pl-2 text-left text-sm font-normal text-muted-foreground transition-colors hover:text-foreground max-md:pl-4"
        >
          <span className="min-w-0 truncate">Agents</span>
          <ChevronRightIcon
            className={cn("size-3.5 shrink-0 transition-transform", !collapsed && "rotate-90")}
          />
        </button>
        <Button
          variant="ghost"
          size="icon"
          aria-label="New agent"
          title="New agent"
          data-testid="sidebar-agents-new"
          className="mobile-touch-target absolute top-1/2 right-1 size-6 -translate-y-1/2"
          onClick={() => navigate(NEW_AGENT_CHAT_PATH)}
        >
          <PlusIcon className="ui-icon" />
        </Button>
      </div>
      {!collapsed && (
        <ul className="flex flex-col">
          <SortableContext
            items={ordered
              .filter((agent) => listedIds.has(agent.id))
              .map((agent) => agentOrderDragId(agent.id))}
            strategy={verticalListSortingStrategy}
          >
            {listedTree.map(({ agent, children }) => {
              const isOpen = expanded[agent.id] ?? children.some((c) => c.is_new);
              const index = indexOf(agent.id);
              return (
                <SortableAgentItem
                  key={agent.id}
                  agent={agent}
                  disabled={index < 0 || saveOrder.isPending}
                  onDropOn={(overAgentId) => reorder(index, indexOf(overAgentId))}
                >
                  {(drag) => (
                    <>
                      <AgentRow
                        agent={agent}
                        drag={drag}
                        ordering={
                          index < 0
                            ? undefined
                            : {
                                disabled: saveOrder.isPending,
                                first: index === 0,
                                last: index === ordered.length - 1,
                                move: (destination) => move(agent.id, destination),
                              }
                        }
                        working={agentWorking(agent.id)}
                        // A collapsed group's waiting tasks show on the row that holds them.
                        needsYou={
                          isOpen
                            ? agentNeedsYou(agent.id).length
                            : questionsWaiting([agent.id, ...children.map((c) => c.id)])
                        }
                        active={agent.id === activeAgentId}
                        onOpen={() => {
                          // Show the agents its pill counted, so their own pills lead on.
                          if (!isOpen && children.some((c) => agentNeedsYou(c.id).length > 0)) {
                            setExpanded((e) => ({ ...e, [agent.id]: true }));
                          }
                          void open(agent);
                        }}
                        onOpenSettings={() => navigate(omniAgentSettingsPath(agent.id))}
                        {...rowActions(agent)}
                        onShare={canEditOmniAgent(agent) ? () => setSharing(agent) : undefined}
                        onRename={canEditOmniAgent(agent) ? () => setRenaming(agent) : undefined}
                        caret={
                          children.length > 0
                            ? {
                                open: isOpen,
                                toggle: () => setExpanded((e) => ({ ...e, [agent.id]: !isOpen })),
                              }
                            : undefined
                        }
                      />
                      {children.length > 0 && isOpen && (
                        <ul
                          className="flex flex-col"
                          data-testid={`sidebar-agent-children-${agent.id}`}
                        >
                          {children.map((child) => (
                            <li key={child.id}>
                              <AgentRow
                                agent={child}
                                working={agentWorking(child.id)}
                                needsYou={agentNeedsYou(child.id).length}
                                nested
                                active={child.id === activeAgentId}
                                onOpen={() => {
                                  // Keep the row the viewer just opened in view.
                                  setExpanded((e) => ({ ...e, [agent.id]: true }));
                                  void open(child);
                                }}
                                onOpenSettings={() => navigate(omniAgentSettingsPath(child.id))}
                                onPromote={() => void promote(child)}
                                {...rowActions(child)}
                                onShare={
                                  canEditOmniAgent(child) ? () => setSharing(child) : undefined
                                }
                                onRename={
                                  canEditOmniAgent(child) ? () => setRenaming(child) : undefined
                                }
                              />
                            </li>
                          ))}
                        </ul>
                      )}
                    </>
                  )}
                </SortableAgentItem>
              );
            })}
          </SortableContext>
          {hiddenAgentCount > 0 && !showAllAgents && (
            <li>
              {/* Mirrors the project folder's Show more row, without its indent. */}
              <button
                type="button"
                data-testid="agent-show-more"
                onClick={() => setShowAllAgents(true)}
                className={cn(
                  SIDEBAR_ROW,
                  "relative flex w-full cursor-pointer items-center text-left text-muted-foreground transition-colors",
                  SIDEBAR_HOVER_HIGHLIGHT,
                )}
              >
                Show more
              </button>
            </li>
          )}
          {shared.length > 0 && (
            <li data-testid="sidebar-agents-shared">
              <div className="px-2 pt-2 pb-1 text-xs text-muted-foreground max-md:px-4">
                Shared with me
              </div>
              <ul className="flex flex-col">
                {shared.map((agent) => (
                  <li key={agent.id}>
                    <AgentRow
                      agent={agent}
                      working={agentWorking(agent.id)}
                      needsYou={agentNeedsYou(agent.id).length}
                      active={agent.id === activeAgentId}
                      onOpen={() => void open(agent)}
                      onOpenSettings={() => navigate(omniAgentSettingsPath(agent.id))}
                      {...rowActions(agent)}
                      onShare={canEditOmniAgent(agent) ? () => setSharing(agent) : undefined}
                      onRename={canEditOmniAgent(agent) ? () => setRenaming(agent) : undefined}
                    />
                  </li>
                ))}
              </ul>
            </li>
          )}
        </ul>
      )}
      {sharing && <AgentShareForm agent={sharing} onClose={() => setSharing(null)} />}
      {renaming && (
        <RenameAgentDialog
          agent={renaming}
          open
          onOpenChange={(next) => !next && setRenaming(null)}
        />
      )}
      {deleting && (
        <DeleteAgentDialog
          agent={deleting}
          open
          onOpenChange={(next) => !next && setDeleting(null)}
          onDeleted={() => {
            // Its page, or a private agent's it made, is gone with it.
            const active = agents.find((agent) => agent.id === activeAgentId);
            if (active && (active.id === deleting.id || active.created_by === deleting.id)) {
              navigate("/");
            }
          }}
        />
      )}
    </section>
  );
}

type AgentRowDrag = Pick<ReturnType<typeof useSortable>, "attributes" | "listeners">;

/**
 * A top-level agent's list item, sortable the way project folders are: a mouse drag or
 * Space on the row moves it, with the same insertion line; touch keeps scrolling and
 * uses the row menu's Move.
 */
function SortableAgentItem({
  agent,
  disabled,
  onDropOn,
  children,
}: {
  agent: OmniAgent;
  disabled: boolean;
  onDropOn: (overAgentId: string) => void;
  children: (drag: AgentRowDrag | undefined) => ReactNode;
}) {
  const data: AgentOrderDragData = { type: "agent-order", name: agent.name, dropOn: onDropOn };
  const sortable = useSortable({ id: agentOrderDragId(agent.id), data, disabled });
  const insertion =
    sortable.isOver && !sortable.isDragging && sortable.activeIndex >= 0
      ? sortable.activeIndex < sortable.index
        ? "after"
        : "before"
      : undefined;
  return (
    <li
      ref={sortable.setNodeRef}
      className={cn("relative", sortable.isDragging && "opacity-40")}
      data-agent-order-id={agent.id}
    >
      {insertion && (
        <span
          data-testid="agent-order-insertion"
          className="pointer-events-none absolute inset-x-0 z-10 h-0.5 bg-primary"
          style={insertion === "before" ? { top: 0 } : { bottom: 0 }}
        />
      )}
      {children(disabled ? undefined : sortable)}
    </li>
  );
}

function AgentRow({
  agent,
  drag,
  ordering,
  working = false,
  needsYou = 0,
  nested = false,
  active = false,
  caret,
  onOpen,
  onOpenSettings,
  onPromote,
  onShare,
  onRename,
  onArchive,
  onDelete,
}: {
  agent: OmniAgent;
  /** Drag-to-reorder bindings for a top-level agent the viewer owns. */
  drag?: AgentRowDrag;
  /** The row menu's Move submenu, for touch and for anyone who prefers a menu. */
  ordering?: AgentRowOrdering;
  /** A turn is running in one of its sessions, its task workers' included. */
  working?: boolean;
  /** How many of its tasks, or its collapsed group's, wait on the viewer. */
  needsYou?: number;
  nested?: boolean;
  /** Whether the open chat is this agent's thread. */
  active?: boolean;
  caret?: { open: boolean; toggle: () => void };
  onOpen: () => void;
  onOpenSettings: () => void;
  onPromote?: () => void;
  onShare?: () => void;
  /** Absent for Omni, which keeps its name, and when the caller can't edit the agent. */
  onRename?: () => void;
  onArchive?: () => void;
  onDelete?: () => void;
}) {
  const testId = `sidebar-agent-${agent.builtin ?? agent.id}`;
  // Omni can't be deleted, only reset from its Settings page, so its row has no menu.
  const menu = agent.builtin !== "omni";
  // Only its owner and Managers change an agent's look.
  const [pickingIcon, setPickingIcon] = useState(false);
  const canChangeIcon = menu && canEditOmniAgent(agent);
  return (
    <div className="group/agent relative flex items-center">
      <AgentHoverCard agent={agent} testId={`${testId}-entry`}>
        <button
          {...drag?.attributes}
          aria-disabled={undefined}
          // Touch retains scrolling and long-press menus, which include move actions.
          onMouseDown={(event) => drag?.listeners?.onMouseDown?.(event)}
          onKeyDown={(event) => drag?.listeners?.onKeyDown?.(event)}
          type="button"
          data-testid={testId}
          aria-current={active ? "page" : undefined}
          onClick={onOpen}
          className={cn(
            SIDEBAR_ROW,
            SIDEBAR_HOVER_HIGHLIGHT,
            active && SIDEBAR_ACTIVE_HIGHLIGHT,
            "flex w-full items-center border-0 text-left text-foreground transition-colors",
            nested && "pl-7",
            // On a phone each row action is a 44px target, so the label leaves room for them.
            // Omni has no menu but keeps its slot, so every row's spinner shares one column.
            "pr-8 max-md:pr-12",
            caret && menu && "pr-14 max-md:pr-[5.5rem]",
          )}
        >
          <AgentIcon agent={agent} />
          <span className="min-w-0 truncate">{agent.name}</span>
          {needsYou > 0 && (
            <span data-testid={`${testId}-needs-you`} className="ml-auto flex shrink-0 pl-1">
              <AttentionCount
                count={needsYou}
                label={`${needsYou} ${needsYou === 1 ? "task needs" : "tasks need"} you`}
              />
            </span>
          )}
          {working && (
            <span
              data-testid={`${testId}-working`}
              aria-label={`${agent.name} is working`}
              role="status"
              className={cn("flex shrink-0 items-center pl-1", needsYou === 0 && "ml-auto")}
            >
              <RunningDot />
            </span>
          )}
        </button>
      </AgentHoverCard>
      {caret && (
        <Button
          variant="ghost"
          size="icon"
          aria-label={
            caret.open ? `Hide agents ${agent.name} made` : `Show agents ${agent.name} made`
          }
          aria-expanded={caret.open}
          data-testid={`${testId}-caret`}
          className={cn(
            "mobile-touch-target absolute top-1/2 right-1 size-6 -translate-y-1/2",
            // A phone keeps every row's "…" at the edge, so the caret sits one target in;
            // a row with no menu (Omni) puts its caret in the menu's slot.
            menu ? "max-md:right-11" : "max-md:right-0",
          )}
          onClick={caret.toggle}
        >
          <ChevronRightIcon
            className={cn("size-3.5 transition-transform", caret.open && "rotate-90")}
          />
        </Button>
      )}
      {menu && (
        <AgentRowMenu
          agent={agent}
          testId={testId}
          besideCaret={Boolean(caret)}
          onOpenSettings={onOpenSettings}
          ordering={ordering}
          onChangeIcon={canChangeIcon ? () => setPickingIcon(true) : undefined}
          onPromote={onPromote}
          onShare={onShare}
          onRename={onRename}
          onArchive={onArchive}
          onDelete={onDelete}
        />
      )}
      {canChangeIcon && (
        <AgentIconPicker
          agent={agent}
          testId={testId}
          besideCaret={Boolean(caret)}
          open={pickingIcon}
          onOpenChange={setPickingIcon}
        />
      )}
    </div>
  );
}

/** The palette "Change icon" opens, anchored where the row's "…" menu sits. */
function AgentIconPicker({
  agent,
  testId,
  besideCaret,
  open,
  onOpenChange,
}: {
  agent: OmniAgent;
  testId: string;
  besideCaret: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const changeIcon = useChangeAgentIcon();
  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <PopoverAnchor
        aria-hidden="true"
        className={cn(
          "pointer-events-none absolute top-1/2 size-6 -translate-y-1/2",
          besideCaret ? "right-7 max-md:right-0" : "right-1 max-md:right-0",
        )}
      />
      <PopoverContent align="start" className="w-auto p-1" data-testid={`${testId}-icon-picker`}>
        <AgentIconPalette
          value={agent.icon}
          testId={`${testId}-icon-palette`}
          onPick={(icon) => {
            onOpenChange(false);
            if (icon !== agent.icon) changeIcon.mutate({ agent, icon });
          }}
        />
      </PopoverContent>
    </Popover>
  );
}

/** An agent row's "…" menu: the row actions menu, worded for an agent. */
interface AgentRowOrdering {
  disabled: boolean;
  first: boolean;
  last: boolean;
  move: (destination: ProjectMoveDestination) => void;
}

function AgentRowMenu({
  agent,
  testId,
  besideCaret,
  ordering,
  onOpenSettings,
  onChangeIcon,
  onPromote,
  onShare,
  onRename,
  onArchive,
  onDelete,
}: {
  agent: OmniAgent;
  testId: string;
  besideCaret: boolean;
  ordering?: AgentRowOrdering;
  onOpenSettings: () => void;
  /** Opens the icon palette; absent for Omni and when the caller can't edit the agent. */
  onChangeIcon?: () => void;
  onPromote?: () => void;
  /** Opens the share dialog; absent when the caller can't share the agent. */
  onShare?: () => void;
  onRename?: () => void;
  onArchive?: () => void;
  onDelete?: () => void;
}) {
  const link = () => `${window.location.origin}${agentDestination(agent, null)}`;
  // Opened once the menu has closed: its focus trap would pull focus out of the palette.
  const changeIconOnCloseRef = useRef(false);
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="icon"
          aria-label={`${agent.name} actions`}
          data-testid={`${testId}-menu`}
          className={cn(
            "mobile-touch-target absolute top-1/2 size-6 -translate-y-1/2",
            besideCaret ? "right-7 max-md:right-0" : "right-1 max-md:right-0",
            // Wide screens reveal it on hover or keyboard focus, as project and session rows do;
            // touch screens of any width have no hover, so it stays shown there.
            "md:opacity-0 md:group-hover/agent:opacity-100 md:group-has-[:focus-visible]/agent:opacity-100 md:group-has-[[data-state=open]]/agent:opacity-100 pointer-coarse:opacity-100",
          )}
        >
          <MoreHorizontalIcon className="ui-icon" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        className={cn("min-w-44", SIDEBAR_PHONE_MENU)}
        onCloseAutoFocus={(event) => {
          if (!changeIconOnCloseRef.current) return;
          changeIconOnCloseRef.current = false;
          event.preventDefault();
          onChangeIcon?.();
        }}
      >
        {onPromote && (
          <DropdownMenuItem data-testid={`${testId}-promote`} onSelect={onPromote}>
            <ArrowUpToLineIcon />
            Promote
          </DropdownMenuItem>
        )}
        {onRename && (
          <DropdownMenuItem data-testid={`${testId}-rename`} onSelect={onRename}>
            <PencilIcon />
            Rename
          </DropdownMenuItem>
        )}
        <DropdownMenuItem data-testid={`${testId}-share`} disabled={!onShare} onSelect={onShare}>
          <UserPlusIcon />
          Share…
        </DropdownMenuItem>
        {onChangeIcon && (
          <DropdownMenuItem
            data-testid={`${testId}-change-icon`}
            onSelect={() => {
              changeIconOnCloseRef.current = true;
            }}
          >
            <SmilePlusIcon />
            Change icon
          </DropdownMenuItem>
        )}
        <DropdownMenuItem data-testid={`${testId}-settings`} onSelect={onOpenSettings}>
          <SlidersHorizontalIcon />
          Agent settings
        </DropdownMenuItem>
        <DropdownMenuItem
          data-testid={`${testId}-copy-link`}
          onSelect={() => copyLinkWithToast(link())}
        >
          <LinkIcon />
          Copy link
        </DropdownMenuItem>
        {ordering && (
          <DropdownMenuSub>
            <DropdownMenuSubTrigger className="mobile-touch-target" data-testid={`${testId}-move`}>
              <ArrowUpDownIcon />
              Move
            </DropdownMenuSubTrigger>
            <DropdownMenuSubContent>
              {PROJECT_MOVE_DESTINATIONS.map((destination) => (
                <DropdownMenuItem
                  key={destination}
                  disabled={
                    ordering.disabled ||
                    (destination === "up" || destination === "top" ? ordering.first : ordering.last)
                  }
                  onSelect={() => ordering.move(destination)}
                >
                  {PROJECT_MOVE_MENU_LABELS[destination]}
                </DropdownMenuItem>
              ))}
            </DropdownMenuSubContent>
          </DropdownMenuSub>
        )}
        <DropdownMenuSeparator />
        <DropdownMenuItem
          data-testid={`${testId}-archive`}
          disabled={!onArchive}
          onSelect={onArchive}
        >
          <ArchiveIcon />
          Archive
        </DropdownMenuItem>
        <DropdownMenuItem
          variant="destructive"
          data-testid={`${testId}-delete`}
          disabled={!onDelete}
          onSelect={onDelete}
        >
          <Trash2Icon />
          Delete
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
