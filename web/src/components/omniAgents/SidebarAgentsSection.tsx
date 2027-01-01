// Sidebar "Agents" section: lists persistent Omni Agents with avatar, name,
// and live working indicator, plus "+ New agent" to start a zero-form agent.

import { useQuery } from "@tanstack/react-query";
import { PlusIcon } from "lucide-react";
import { useMemo, useState } from "react";

import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { Button } from "@/components/ui/button";
import { useLoadedConversationsSelector } from "@/hooks/useSidebarData";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import {
  agentOfChat,
  getOmniAgentThread,
  listOmniAgents,
  NEW_AGENT_CHAT_PATH,
  NEW_AGENT_PARAM,
  OMNI_AGENTS_QUERY_KEY,
  type OmniAgent,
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
  const { conversationId } = useParams<{ conversationId?: string }>();
  const [searchParams] = useSearchParams();
  const [openingAgentId, setOpeningAgentId] = useState<string | null>(null);

  const agentsQuery = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    enabled: factoryAvailable,
  });

  const loadedRows = useLoadedConversationsSelector((snapshot) => snapshot.rows);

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
      const fromRow = agentOfChat(row?.labels, row?.project_id);
      if (fromRow) return fromRow;
    }
    return searchParams.get("agent") || null;
  }, [conversationId, loadedRows, searchParams]);

  const isNewAgentActive = !conversationId && searchParams.get(NEW_AGENT_PARAM) === "1";

  const agents = useMemo(
    () => (agentsQuery.data ?? []).filter((agent) => !agent.warm && !agent.deleted_at),
    [agentsQuery.data],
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
        return (
          <Button
            key={agent.id}
            type="button"
            variant="ghost"
            disabled={isOpening}
            aria-current={isActive ? "page" : undefined}
            data-testid={`sidebar-agent-${agent.id}`}
            data-agent-active={isActive ? "true" : undefined}
            onClick={() => void handleSelectAgent(agent)}
            className={cn(
              SIDEBAR_ROW,
              "w-full justify-start border-0 font-normal mobile-touch-target min-h-[44px] md:min-h-0",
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
    </section>
  );
}
