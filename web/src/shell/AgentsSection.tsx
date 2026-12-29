import { useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArchiveIcon,
  ArrowUpToLineIcon,
  ChevronRightIcon,
  LinkIcon,
  MoreHorizontalIcon,
  PlusIcon,
  SlidersHorizontalIcon,
  SmilePlusIcon,
  Trash2Icon,
  UserPlusIcon,
} from "lucide-react";
import { AgentHoverCard } from "@/components/omniAgents/AgentHoverCard";
import { RunningDot } from "@/components/RunningDot";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useLocation, useNavigate, useParams, useRebasePath } from "@/lib/routing";
import { useOmniAgentThreadId } from "@/hooks/useIsOmniAgentThread";
import { useOmniAgentsWorking } from "@/hooks/useOmniAgentsWorking";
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
import { AgentShareForm } from "@/projectHome/FactoryShareDialog";
import { copyLinkWithToast } from "./copyLinkWithToast";
import { DeleteAgentDialog } from "./DeleteAgentDialog";
import { useArchiveAgent } from "./useArchiveAgent";
import {
  SESSION_STATE_DOT_SLOT_CLASS,
  SIDEBAR_ACTIVE_HIGHLIGHT,
  SIDEBAR_HOVER_HIGHLIGHT,
  SIDEBAR_PHONE_MENU,
  SIDEBAR_ROW,
} from "./sidebarStyles";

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
  // Creators the viewer expanded or collapsed by hand; otherwise a creator is open
  // only while one of its agents is still new.
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const queryClient = useQueryClient();
  const { data: agents = [] } = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    staleTime: 30_000,
  });
  const { agentWorking } = useOmniAgentsWorking({ enabled: agents.length > 0 });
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

  const open = async (agent: OmniAgent) => {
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
    navigate(agentDestination(agent, conversationId));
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
          {tree.map(({ agent, children }) => {
            const isOpen = expanded[agent.id] ?? children.some((c) => c.is_new);
            return (
              <li key={agent.id}>
                <AgentRow
                  agent={agent}
                  working={agentWorking(agent.id)}
                  active={agent.id === activeAgentId}
                  onOpen={() => void open(agent)}
                  onOpenSettings={() => navigate(omniAgentSettingsPath(agent.id))}
                  {...rowActions(agent)}
                  onShare={canEditOmniAgent(agent) ? () => setSharing(agent) : undefined}
                  hidesNewAgent={!isOpen && children.some((c) => c.is_new)}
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
                  <ul className="flex flex-col" data-testid={`sidebar-agent-children-${agent.id}`}>
                    {children.map((child) => (
                      <li key={child.id}>
                        <AgentRow
                          agent={child}
                          working={agentWorking(child.id)}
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
                          onShare={canEditOmniAgent(child) ? () => setSharing(child) : undefined}
                        />
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            );
          })}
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
                      active={agent.id === activeAgentId}
                      onOpen={() => void open(agent)}
                      onOpenSettings={() => navigate(omniAgentSettingsPath(agent.id))}
                      {...rowActions(agent)}
                      onShare={canEditOmniAgent(agent) ? () => setSharing(agent) : undefined}
                    />
                  </li>
                ))}
              </ul>
            </li>
          )}
        </ul>
      )}
      {sharing && <AgentShareForm agent={sharing} onClose={() => setSharing(null)} />}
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

function AgentRow({
  agent,
  working = false,
  nested = false,
  active = false,
  caret,
  hidesNewAgent = false,
  onOpen,
  onOpenSettings,
  onPromote,
  onShare,
  onArchive,
  onDelete,
}: {
  agent: OmniAgent;
  /** A turn is running in one of its sessions, its task workers' included. */
  working?: boolean;
  nested?: boolean;
  /** Whether the open chat is this agent's thread. */
  active?: boolean;
  caret?: { open: boolean; toggle: () => void };
  /** Its collapsed group holds a new agent, so the row carries the mark instead. */
  hidesNewAgent?: boolean;
  onOpen: () => void;
  onOpenSettings: () => void;
  onPromote?: () => void;
  onShare?: () => void;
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
            (caret || menu) && "pr-8 max-md:pr-12",
            caret && menu && "pr-14 max-md:pr-[5.5rem]",
          )}
        >
          <AgentIcon agent={agent} />
          <span className="min-w-0 truncate">{agent.name}</span>
          {working && (
            <span
              data-testid={`${testId}-working`}
              aria-label={`${agent.name} is working`}
              role="status"
              // The same slot and spinner as a running session row's marker, so it
              // sits one slot left of the "…" menu instead of against it.
              className={cn("ml-auto flex h-5 shrink-0 items-center", SESSION_STATE_DOT_SLOT_CLASS)}
            >
              <RunningDot className="size-3" />
            </span>
          )}
          {(agent.is_new || hidesNewAgent) && (
            <span
              data-testid={`${testId}-new`}
              className={cn(
                !working && "ml-auto",
                "shrink-0 rounded px-1 text-xs font-medium text-primary",
              )}
            >
              new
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
          className="mobile-touch-target absolute top-1/2 right-1 size-6 -translate-y-1/2 max-md:right-0"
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
          onChangeIcon={canChangeIcon ? () => setPickingIcon(true) : undefined}
          onPromote={onPromote}
          onShare={onShare}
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
          besideCaret ? "right-7 max-md:right-11" : "right-1 max-md:right-0",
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
function AgentRowMenu({
  agent,
  testId,
  besideCaret,
  onOpenSettings,
  onChangeIcon,
  onPromote,
  onShare,
  onArchive,
  onDelete,
}: {
  agent: OmniAgent;
  testId: string;
  besideCaret: boolean;
  onOpenSettings: () => void;
  /** Opens the icon palette; absent for Omni and when the caller can't edit the agent. */
  onChangeIcon?: () => void;
  onPromote?: () => void;
  /** Opens the share dialog; absent when the caller can't share the agent. */
  onShare?: () => void;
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
            besideCaret ? "right-7 max-md:right-11" : "right-1 max-md:right-0",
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
