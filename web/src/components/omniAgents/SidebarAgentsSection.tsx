// Sidebar "Agents" section: lists persistent Omni Agents with avatar, name,
// and live working indicator, plus "+ New agent" to start a zero-form agent.

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { MoreHorizontalIcon, PencilIcon, PlusIcon, SettingsIcon, Trash2Icon } from "lucide-react";
import { type FormEvent, useMemo, useState } from "react";

import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { AgentSettingsDialog } from "@/components/omniAgents/AgentSettingsDialog";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { useSession } from "@/hooks/useSession";
import { useLoadedConversationsSelector } from "@/hooks/useSidebarData";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { deleteOmniAgent } from "@/lib/omniAgentExtrasApi";
import {
  agentOfChat,
  getOmniAgentThread,
  listOmniAgents,
  NEW_AGENT_CHAT_PATH,
  NEW_AGENT_PARAM,
  OMNI_AGENTS_QUERY_KEY,
  type OmniAgent,
  updateOmniAgent,
} from "@/lib/omniAgentsApi";
import { Link, useNavigate, useParams, useSearchParams } from "@/lib/routing";
import { cn } from "@/lib/utils";
import {
  SIDEBAR_ACTIVE_HIGHLIGHT,
  SIDEBAR_HOVER_HIGHLIGHT,
  SIDEBAR_ROW,
} from "@/shell/sidebarStyles";

export interface SidebarAgentsSectionProps {
  /** Called after selecting an agent or starting a new agent (closes mobile drawer). */
  onNavigate?: () => void;
  /** Optional extra set of agent IDs currently working (merged with live sidebar rows). */
  workingAgentIds?: ReadonlySet<string>;
}

/**
 * Persistent Omni Agents section for the sidebar (desktop and mobile drawer).
 * Hidden when `factory_available` is not enabled on the server.
 */
export function SidebarAgentsSection({
  onNavigate,
  workingAgentIds: extraWorkingAgentIds,
}: SidebarAgentsSectionProps) {
  const serverInfo = useServerInfo();
  const factoryAvailable = serverInfo !== "loading" && serverInfo.factory_available === true;
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { conversationId } = useParams<{ conversationId?: string }>();
  const [searchParams] = useSearchParams();
  const [openingAgentId, setOpeningAgentId] = useState<string | null>(null);
  const [renameTarget, setRenameTarget] = useState<OmniAgent | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [renamePending, setRenamePending] = useState(false);
  const [renameError, setRenameError] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<OmniAgent | null>(null);
  const [deletePending, setDeletePending] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [settingsAgentId, setSettingsAgentId] = useState<string | null>(null);

  const agentsQuery = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    enabled: factoryAvailable,
    refetchInterval: 3_000,
  });

  const loadedRows = useLoadedConversationsSelector((snapshot) => snapshot.rows);
  const { session: activeSession } = useSession(conversationId);

  const workingIds = useMemo(() => {
    const ids = new Set<string>(extraWorkingAgentIds);
    for (const row of loadedRows ?? []) {
      const id = agentOfChat(row.labels, row.project_id);
      if (id && (row.status === "running" || row.background_work_running === true)) {
        ids.add(id);
      }
    }
    return ids;
  }, [extraWorkingAgentIds, loadedRows]);

  const activeAgentId = useMemo(() => {
    if (conversationId) {
      const row = loadedRows?.find((item) => item.id === conversationId);
      const fromRow = agentOfChat(
        { ...row?.labels, ...activeSession?.labels },
        activeSession?.projectId ?? row?.project_id,
      );
      if (fromRow) return fromRow;
    }
    return searchParams.get("agent") || null;
  }, [activeSession?.labels, activeSession?.projectId, conversationId, loadedRows, searchParams]);

  const isNewAgentActive = !conversationId && searchParams.get(NEW_AGENT_PARAM) === "1";

  const agents = useMemo(
    () => (agentsQuery.data ?? []).filter((agent) => !agent.warm && !agent.deleted_at),
    [agentsQuery.data],
  );
  const settingsTarget = useMemo(
    () => (settingsAgentId ? (agents.find((agent) => agent.id === settingsAgentId) ?? null) : null),
    [agents, settingsAgentId],
  );

  if (!factoryAvailable) return null;

  const handleSelectAgent = async (agent: OmniAgent) => {
    if (openingAgentId === agent.id) return;
    setOpeningAgentId(agent.id);
    const fallbackUrl = `/?agent=${encodeURIComponent(agent.id)}&project=${encodeURIComponent(agent.name)}`;
    try {
      const thread = await getOmniAgentThread(agent.id);
      if (thread.conversation_id) {
        navigate(`/c/${encodeURIComponent(thread.conversation_id)}`);
      } else {
        navigate(fallbackUrl);
      }
    } catch {
      navigate(fallbackUrl);
    } finally {
      setOpeningAgentId((current) => (current === agent.id ? null : current));
      onNavigate?.();
    }
  };

  const handleOpenRename = (agent: OmniAgent) => {
    setRenameTarget(agent);
    setRenameValue(agent.name);
    setRenameError(null);
  };

  const handleRenameSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!renameTarget || renamePending) return;
    const trimmed = renameValue.trim();
    if (!trimmed) {
      setRenameError("Enter a name for this agent.");
      return;
    }
    if (trimmed === renameTarget.name) {
      setRenameTarget(null);
      return;
    }
    setRenamePending(true);
    setRenameError(null);
    try {
      await updateOmniAgent(renameTarget.id, { name: trimmed });
      await queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY });
      setRenameTarget(null);
    } catch (err) {
      setRenameError(err instanceof Error ? err.message : "Could not rename agent.");
    } finally {
      setRenamePending(false);
    }
  };

  const handleConfirmDelete = async () => {
    if (!deleteTarget || deletePending) return;
    const targetId = deleteTarget.id;
    setDeletePending(true);
    setDeleteError(null);
    try {
      await deleteOmniAgent(targetId);
      await queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY });
      setDeleteTarget(null);
      if (activeAgentId === targetId) {
        navigate("/");
      }
    } catch (err) {
      setDeleteError(err instanceof Error ? err.message : "Could not delete agent.");
    } finally {
      setDeletePending(false);
    }
  };

  return (
    <section
      aria-labelledby="sidebar-agents-heading"
      data-testid="sidebar-agents-section"
      className="mb-4 flex flex-col gap-px"
    >
      <div className="flex items-center justify-between px-2 pb-1">
        <h2
          id="sidebar-agents-heading"
          className="text-xs font-medium text-muted-foreground select-none"
        >
          Agents
        </h2>
      </div>

      {agents.map((agent) => {
        const isActive = activeAgentId === agent.id;
        const isWorking = workingIds.has(agent.id);
        const isOpening = openingAgentId === agent.id;
        const canManage = agent.builtin !== "omni";
        return (
          <div key={agent.id} className="group/agent-row relative flex items-center">
            <Button
              type="button"
              variant="ghost"
              disabled={isOpening}
              aria-current={isActive ? "page" : undefined}
              data-testid={`sidebar-agent-${agent.id}`}
              data-agent-active={isActive ? "true" : undefined}
              onClick={() => void handleSelectAgent(agent)}
              className={cn(
                SIDEBAR_ROW,
                "min-w-0 flex-1 justify-start border-0 font-normal mobile-touch-target min-h-[44px] md:min-h-0",
                canManage && "pr-12 md:pr-8",
                SIDEBAR_HOVER_HIGHLIGHT,
                isActive && SIDEBAR_ACTIVE_HIGHLIGHT,
              )}
            >
              <AgentAvatar
                icon={agent.icon}
                builtin={agent.builtin}
                size={16}
                className="size-4"
                animated={isWorking}
              />
              <span className="min-w-0 flex-1 truncate text-left" title={agent.name}>
                {agent.name}
              </span>
              {isWorking ? (
                <span
                  data-testid={`sidebar-agent-working-${agent.id}`}
                  aria-label={`${agent.name} is working`}
                  className="ml-auto size-2 shrink-0 rounded-full bg-primary animate-pulse"
                />
              ) : null}
            </Button>

            {canManage ? (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-xs"
                    aria-label={`Actions for ${agent.name}`}
                    data-testid={`sidebar-agent-actions-${agent.id}`}
                    className="mobile-touch-target absolute right-0 size-11 min-h-[44px] min-w-[44px] shrink-0 opacity-100 md:right-1 md:size-7 md:min-h-0 md:min-w-0 md:opacity-0 md:group-hover/agent-row:opacity-100 md:group-focus-within/agent-row:opacity-100 data-[state=open]:opacity-100"
                  >
                    <MoreHorizontalIcon aria-hidden="true" className="size-4" />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem
                    data-testid={`sidebar-agent-settings-${agent.id}`}
                    onSelect={() => setSettingsAgentId(agent.id)}
                  >
                    <SettingsIcon aria-hidden="true" className="size-4" />
                    <span>Agent settings</span>
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    data-testid={`sidebar-agent-rename-${agent.id}`}
                    onSelect={() => handleOpenRename(agent)}
                  >
                    <PencilIcon aria-hidden="true" className="size-4" />
                    <span>Rename agent</span>
                  </DropdownMenuItem>
                  <DropdownMenuItem
                    variant="destructive"
                    data-testid={`sidebar-agent-delete-${agent.id}`}
                    onSelect={() => {
                      setDeleteTarget(agent);
                      setDeleteError(null);
                    }}
                  >
                    <Trash2Icon aria-hidden="true" className="size-4" />
                    <span>Delete agent</span>
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            ) : null}
          </div>
        );
      })}

      <Button
        asChild
        variant="ghost"
        data-testid="sidebar-new-agent-button"
        className={cn(
          SIDEBAR_ROW,
          "w-full justify-start border-0 font-normal text-muted-foreground mobile-touch-target min-h-[44px] md:min-h-0",
          SIDEBAR_HOVER_HIGHLIGHT,
          isNewAgentActive && SIDEBAR_ACTIVE_HIGHLIGHT,
        )}
      >
        <Link to={NEW_AGENT_CHAT_PATH} onClick={() => onNavigate?.()}>
          <PlusIcon
            aria-hidden="true"
            className={cn(
              "ui-icon",
              isNewAgentActive
                ? "text-[var(--sidebar-active-foreground)]"
                : "text-muted-foreground",
            )}
          />
          <span className="min-w-0 flex-1 truncate">New agent</span>
        </Link>
      </Button>

      <Dialog
        open={renameTarget !== null}
        onOpenChange={(open) => {
          if (!open && !renamePending) setRenameTarget(null);
        }}
      >
        <DialogContent data-testid="rename-agent-dialog">
          <form onSubmit={(e) => void handleRenameSubmit(e)}>
            <DialogHeader>
              <DialogTitle>Rename agent</DialogTitle>
              <DialogDescription>
                Choose a new name for {renameTarget?.name ?? "this agent"}.
              </DialogDescription>
            </DialogHeader>
            <div className="my-4">
              <Input
                value={renameValue}
                onChange={(e) => setRenameValue(e.target.value)}
                aria-label="Agent name"
                data-testid="rename-agent-input"
                disabled={renamePending}
                autoFocus
              />
              {renameError ? (
                <p role="alert" className="mt-2 text-sm text-destructive">
                  {renameError}
                </p>
              ) : null}
            </div>
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={renamePending}
                onClick={() => setRenameTarget(null)}
              >
                Cancel
              </Button>
              <Button type="submit" disabled={renamePending} data-testid="rename-agent-submit">
                Save
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog
        open={deleteTarget !== null}
        onOpenChange={(open) => {
          if (!open && !deletePending) setDeleteTarget(null);
        }}
      >
        <DialogContent data-testid="delete-agent-dialog">
          <DialogHeader>
            <DialogTitle>Delete agent?</DialogTitle>
            <DialogDescription>
              {deleteTarget
                ? `Remove ${deleteTarget.name} from your agents list? You can restore it later from deleted agents.`
                : "Remove this agent from your agents list?"}
            </DialogDescription>
          </DialogHeader>
          {deleteError ? (
            <p role="alert" className="text-sm text-destructive">
              {deleteError}
            </p>
          ) : null}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              disabled={deletePending}
              onClick={() => setDeleteTarget(null)}
            >
              Cancel
            </Button>
            <Button
              type="button"
              variant="destructive"
              disabled={deletePending}
              data-testid="delete-agent-confirm"
              onClick={() => void handleConfirmDelete()}
            >
              Delete agent
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <AgentSettingsDialog
        agent={settingsTarget}
        open={settingsTarget !== null}
        onOpenChange={(open) => {
          if (!open) setSettingsAgentId(null);
        }}
      />
    </section>
  );
}
