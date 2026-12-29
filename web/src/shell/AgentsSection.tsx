import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowUpToLineIcon,
  BotIcon,
  ChevronRightIcon,
  LinkIcon,
  MoreHorizontalIcon,
  PlusIcon,
  RotateCcwIcon,
  SlidersHorizontalIcon,
  Trash2Icon,
  UserPlusIcon,
} from "lucide-react";
import { toast } from "sonner";
import { AgentEntryHoverCard } from "@/components/omniAgents/AgentEntry";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { RadioGroupSegment, RadioGroupSegmented } from "@/components/ui/radio-group";
import { useLocation, useNavigate, useParams, useRebasePath } from "@/lib/routing";
import { useOmniAgentThreadId } from "@/hooks/useIsOmniAgentThread";
import { cn } from "@/lib/utils";
import {
  DELETED_OMNI_AGENTS_QUERY_KEY,
  OMNI_AGENTS_QUERY_KEY,
  canChatWithOmniAgent,
  canEditOmniAgent,
  createOmniAgent,
  getOmniAgentThread,
  listDeletedOmniAgents,
  listOmniAgents,
  omniAgentSettingsPath,
  promoteOmniAgent,
  restoreOmniAgent,
  type OmniAgent,
} from "@/lib/omniAgentsApi";
import starfishIcon from "@/assets/omnigent-starfish-icon.png";
import { AgentShareDialog } from "./AgentShareDialog";
import { copyLinkWithToast } from "./copyLinkWithToast";
import { DeleteAgentDialog } from "./DeleteAgentDialog";
import {
  SIDEBAR_ACTIVE_HIGHLIGHT,
  SIDEBAR_HOVER_HIGHLIGHT,
  SIDEBAR_PHONE_MENU,
  SIDEBAR_ROW,
} from "./sidebarStyles";

/** Where a click on an agent goes: its thread, or a new chat in its project. */
export function agentDestination(agent: OmniAgent, conversationId: string | null): string {
  if (conversationId) return `/c/${encodeURIComponent(conversationId)}`;
  const project = `/?project=${encodeURIComponent(agent.name)}`;
  // Someone else's agent isn't among the viewer's projects, so name it by id.
  return agent.shared ? `${project}&agent=${encodeURIComponent(agent.id)}` : project;
}

function AgentIcon({ agent }: { agent: OmniAgent }) {
  return agent.icon === "starfish" ? (
    <img src={starfishIcon} alt="" className="size-4 shrink-0" />
  ) : (
    <BotIcon className="ui-icon text-muted-foreground" />
  );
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
  const [creating, setCreating] = useState(false);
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

  const restore = async (agent: OmniAgent) => {
    try {
      await restoreOmniAgent(agent.id);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
      return;
    }
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY }),
      queryClient.invalidateQueries({ queryKey: ["projects"] }),
      queryClient.invalidateQueries({ queryKey: ["conversations"] }),
    ]);
  };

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
          onClick={() => setCreating(true)}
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
                  active={agent.id === activeAgentId}
                  onOpen={() => void open(agent)}
                  onOpenSettings={() => navigate(omniAgentSettingsPath(agent.id))}
                  onDelete={canEditOmniAgent(agent) ? () => setDeleting(agent) : undefined}
                  onShare={canEditOmniAgent(agent) ? () => setSharing(agent) : undefined}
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
                          nested
                          active={child.id === activeAgentId}
                          onOpen={() => {
                            // Keep the row the viewer just opened in view.
                            setExpanded((e) => ({ ...e, [agent.id]: true }));
                            void open(child);
                          }}
                          onOpenSettings={() => navigate(omniAgentSettingsPath(child.id))}
                          onPromote={() => void promote(child)}
                          onDelete={canEditOmniAgent(child) ? () => setDeleting(child) : undefined}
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
                      active={agent.id === activeAgentId}
                      onOpen={() => void open(agent)}
                      onOpenSettings={() => navigate(omniAgentSettingsPath(agent.id))}
                      onDelete={canEditOmniAgent(agent) ? () => setDeleting(agent) : undefined}
                      onShare={canEditOmniAgent(agent) ? () => setSharing(agent) : undefined}
                    />
                  </li>
                ))}
              </ul>
            </li>
          )}
        </ul>
      )}
      {!collapsed && <RecentlyDeletedAgents onRestore={(agent) => void restore(agent)} />}
      {sharing && <AgentShareDialog agent={sharing} onClose={() => setSharing(null)} />}
      {deleting && (
        <DeleteAgentDialog
          agent={deleting}
          open
          onOpenChange={(next) => !next && setDeleting(null)}
          onDeleted={() => {
            const gone = deleting;
            toast(`Deleted ${gone.name}`, {
              action: { label: "Undo", onClick: () => void restore(gone) },
            });
          }}
        />
      )}
      <NewAgentDialog
        open={creating}
        onOpenChange={setCreating}
        onCreated={(agent) => navigate(agentDestination(agent, null))}
      />
    </section>
  );
}

function AgentRow({
  agent,
  nested = false,
  active = false,
  caret,
  onOpen,
  onOpenSettings,
  onPromote,
  onShare,
  onDelete,
}: {
  agent: OmniAgent;
  nested?: boolean;
  /** Whether the open chat is this agent's thread. */
  active?: boolean;
  caret?: { open: boolean; toggle: () => void };
  onOpen: () => void;
  onOpenSettings: () => void;
  onPromote?: () => void;
  onShare?: () => void;
  onDelete?: () => void;
}) {
  const testId = `sidebar-agent-${agent.builtin ?? agent.id}`;
  // Omni can't be deleted, only reset from its Settings page, so its row has no menu.
  const menu = agent.builtin !== "omni";
  return (
    <div className="group/agent relative flex items-center">
      <AgentEntryHoverCard agent={agent} testId={`${testId}-entry`}>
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
          {agent.is_new && (
            <span
              data-testid={`${testId}-new`}
              className="ml-auto shrink-0 rounded px-1 text-xs font-medium text-primary"
            >
              new
            </span>
          )}
        </button>
      </AgentEntryHoverCard>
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
          onPromote={onPromote}
          onShare={onShare}
          onDelete={onDelete}
        />
      )}
    </div>
  );
}

/** An agent row's "…" menu: the row actions menu, worded for an agent. */
function AgentRowMenu({
  agent,
  testId,
  besideCaret,
  onOpenSettings,
  onPromote,
  onShare,
  onDelete,
}: {
  agent: OmniAgent;
  testId: string;
  besideCaret: boolean;
  onOpenSettings: () => void;
  onPromote?: () => void;
  /** Opens the share dialog; absent when the caller can't share the agent. */
  onShare?: () => void;
  onDelete?: () => void;
}) {
  const link = () => `${window.location.origin}${agentDestination(agent, null)}`;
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
      <DropdownMenuContent align="start" className={cn("min-w-44", SIDEBAR_PHONE_MENU)}>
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
          variant="destructive"
          data-testid={`${testId}-delete`}
          disabled={!onDelete}
          onSelect={onDelete}
        >
          <Trash2Icon />
          Delete agent
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** Deleted agents the viewer can still restore; hidden while there are none. */
function RecentlyDeletedAgents({ onRestore }: { onRestore: (agent: OmniAgent) => void }) {
  const [open, setOpen] = useState(false);
  const { data: deleted = [] } = useQuery({
    queryKey: DELETED_OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listDeletedOmniAgents(signal),
    staleTime: 30_000,
  });
  if (deleted.length === 0) return null;
  return (
    <div data-testid="sidebar-agents-deleted">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
        className={cn(
          SIDEBAR_ROW,
          SIDEBAR_HOVER_HIGHLIGHT,
          "flex w-full items-center border-0 text-left text-muted-foreground transition-colors",
        )}
      >
        <Trash2Icon className="ui-icon" />
        <span className="min-w-0 truncate">Recently deleted</span>
        <span className="ml-auto shrink-0 text-xs">{deleted.length}</span>
      </button>
      {open && (
        <ul className="flex flex-col">
          {deleted.map((agent) => (
            <li
              key={agent.id}
              className={cn(SIDEBAR_ROW, "flex items-center pl-7 text-muted-foreground")}
            >
              <span className="min-w-0 truncate" title={restoreHint(agent)}>
                {agent.name}
              </span>
              <Button
                variant="ghost"
                size="sm"
                data-testid={`sidebar-agent-${agent.id}-restore`}
                className="ml-auto h-6 shrink-0 px-2"
                onClick={() => onRestore(agent)}
              >
                <RotateCcwIcon className="ui-icon" />
                Restore
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** "Can be restored until Jan 28", for a deleted agent's row. */
export function restoreHint(agent: OmniAgent): string {
  if (!agent.restore_until) return "Can be restored";
  const until = new Date(agent.restore_until * 1000).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
  });
  return `Can be restored until ${until}`;
}

function NewAgentDialog({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: (agent: OmniAgent) => void;
}) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const agent = await createOmniAgent({ name: name.trim() });
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY }),
        // The composer resolves `?project=` from the projects list.
        queryClient.invalidateQueries({ queryKey: ["projects"] }),
      ]);
      setName("");
      onOpenChange(false);
      onCreated(agent);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <form onSubmit={(event) => void submit(event)} className="flex flex-col gap-3">
          <DialogHeader>
            <DialogTitle>New agent</DialogTitle>
            <DialogDescription>
              An agent keeps one ongoing thread with you. Give it a purpose and instructions later
              in Agent settings.
            </DialogDescription>
          </DialogHeader>
          <Input
            aria-label="Name"
            placeholder="Name"
            value={name}
            maxLength={120}
            onChange={(event) => setName(event.target.value)}
            autoFocus
          />
          <div className="flex flex-col gap-1.5">
            <span id="new-agent-owner" className="text-sm font-medium">
              Owner
            </span>
            {/* Service principal owners need their credentials connected first. */}
            <RadioGroupSegmented aria-labelledby="new-agent-owner" value="me">
              <RadioGroupSegment value="me" data-testid="new-agent-owner-me">
                You
              </RadioGroupSegment>
              <RadioGroupSegment
                value="service_principal"
                disabled
                data-testid="new-agent-owner-service-principal"
              >
                A service principal
              </RadioGroupSegment>
            </RadioGroupSegmented>
            <span className="text-sm text-muted-foreground">
              It works with your credentials. Service principal owners are coming.
            </span>
          </div>
          {/* The server pins this on each of the agent's sessions at its first launch. */}
          <div
            className="flex items-baseline justify-between gap-3 text-sm"
            data-testid="new-agent-model"
            title="Its chats start on the strongest model the host offers. Pick another in any chat."
          >
            <span className="font-medium">Model</span>
            <span className="text-muted-foreground">Strongest available · Medium effort</span>
          </div>
          {error && <p className="text-sm text-destructive">{error}</p>}
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={saving || name.trim() === ""}>
              Create
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
