// Thin workspace host for active Omni Agent conversations: mounts the pinned
// Goals + Tasks panel (`AgentTasksPanel`) beside desktop chat (and in a mobile
// drawer on phone) and renders `TaskFocusTray` (`<- Back to <agent>`) for task
// chats or task-focused threads so navigation never hits a dead end.
//
// Keeps a stable DOM tree around `children` whether or not `agentId` is loaded,
// so routed pages (including ChatPage) never remount when session labels arrive.

import { useQuery } from "@tanstack/react-query";
import { ListTodoIcon, PanelRightCloseIcon, PanelRightOpenIcon } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { NewAgentLandingView } from "@/components/omniAgents/NewAgentLandingView";
import { useSessionStart } from "@/components/sessionStart/SessionStartFields";
import { Button } from "@/components/ui/button";
import { useSession } from "@/hooks/useSession";
import { useLoadedConversation } from "@/hooks/useSidebarData";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import {
  agentOfChat,
  claimOmniAgentThread,
  getOmniAgentThread,
  listOmniAgents,
  NEW_AGENT_PARAM,
  OMNI_AGENT_TASK_CHAT_LABEL,
  OMNI_AGENTS_QUERY_KEY,
} from "@/lib/omniAgentsApi";
import { useLocation, useNavigate, useSearchParams } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { openGlobalTask } from "@/pages/globalTasks/openGlobalTask";
import { AgentTasksPanel } from "@/shell/agentTasks/AgentTasksPanel";
import { TaskFocusTray } from "@/shell/agentTasks/TaskFocusTray";
import { MobilePanelDrawer } from "@/shell/MobilePanelDrawer";
import { clearTaskFocus, hostTaskDetailInPanel, useFocusedTask } from "@/store/taskFocus";

function AgentThreadBootstrap({ agentId, agentName }: { agentId: string; agentName: string }) {
  const navigate = useNavigate();
  const sessionStart = useSessionStart("omni-agent");
  const startedForRef = useRef<string | null>(null);

  useEffect(() => {
    if (!sessionStart.ready || startedForRef.current === agentId) return;
    startedForRef.current = agentId;
    let cancelled = false;

    void (async () => {
      try {
        const existing = await getOmniAgentThread(agentId);
        if (cancelled) return;
        if (existing.conversation_id) {
          navigate(`/c/${encodeURIComponent(existing.conversation_id)}`, { replace: true });
          return;
        }
        const { session } = await sessionStart.create({
          projectId: agentId,
          title: agentName,
          text: "",
          sendsTextOnOpen: false,
        });
        if (cancelled) return;
        let targetConversationId = session.id;
        try {
          const claimed = await claimOmniAgentThread(agentId, session.id);
          if (claimed.conversation_id) targetConversationId = claimed.conversation_id;
        } catch {
          // The session already lives in the agent's project and will be adopted on reselect.
        }
        if (!cancelled) {
          navigate(`/c/${encodeURIComponent(targetConversationId)}`, { replace: true });
        }
      } catch {
        // Leave the user on the agent landing view if session creation fails.
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [agentId, agentName, navigate, sessionStart]);

  return null;
}

export interface AgentWorkspaceHostProps {
  /** Active route conversation id (undefined on non-session routes or temp ids). */
  conversationId: string | undefined;
  children?: ReactNode;
}

/**
 * Wraps the shell's main outlet with a stable flex container so `children`
 * never remounts as session metadata loads. When the active conversation
 * belongs to a persistent Omni Agent, renders `AgentTasksPanel` and
 * `TaskFocusTray` as siblings around `children`.
 */
export function AgentWorkspaceHost({ conversationId, children }: AgentWorkspaceHostProps) {
  const serverInfo = useServerInfo();
  const factoryAvailable = serverInfo !== "loading" && serverInfo.factory_available === true;
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams] = useSearchParams();

  const serverConversationId =
    conversationId && !conversationId.startsWith("temp:") ? conversationId : undefined;
  const isHomeRoute = location.pathname === "/" || location.pathname === "";
  const isNewAgentLanding =
    factoryAvailable &&
    !serverConversationId &&
    isHomeRoute &&
    searchParams.get(NEW_AGENT_PARAM) === "1";
  const urlAgentId =
    factoryAvailable && !serverConversationId && isHomeRoute
      ? searchParams.get("agent")?.trim() || null
      : null;

  const activeConv = useLoadedConversation(serverConversationId);
  const { session: activeSession } = useSession(serverConversationId);

  const labels = useMemo(
    () => ({ ...activeConv?.labels, ...activeSession?.labels }),
    [activeConv?.labels, activeSession?.labels],
  );
  const projectId = activeSession?.projectId ?? activeConv?.project_id ?? null;
  const agentId = factoryAvailable ? (agentOfChat(labels, projectId) ?? urlAgentId) : null;
  const isTaskChat = Boolean(labels[OMNI_AGENT_TASK_CHAT_LABEL]);
  const focusedTask = useFocusedTask(serverConversationId);

  const [desktopPanelOpen, setDesktopPanelOpen] = useState(true);
  const [mobilePanelOpen, setMobilePanelOpen] = useState(false);
  const navigatingBackRef = useRef(false);

  const agentsQuery = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    enabled: agentId !== null,
  });

  const agent = useMemo(
    () => (agentId ? ((agentsQuery.data ?? []).find((a) => a.id === agentId) ?? null) : null),
    [agentId, agentsQuery.data],
  );

  // Close the phone sheet when switching conversations.
  useEffect(() => {
    setMobilePanelOpen(false);
  }, [serverConversationId]);

  useEffect(() => {
    if (!agentId || !serverConversationId || (!desktopPanelOpen && !mobilePanelOpen)) return;
    return hostTaskDetailInPanel(serverConversationId);
  }, [agentId, serverConversationId, desktopPanelOpen, mobilePanelOpen]);

  const handleBackToAgent = useCallback(async () => {
    if (!agentId || navigatingBackRef.current) return;
    navigatingBackRef.current = true;
    try {
      if (serverConversationId) clearTaskFocus(serverConversationId);
      try {
        const thread = await getOmniAgentThread(agentId);
        if (thread.conversation_id) {
          navigate(`/c/${encodeURIComponent(thread.conversation_id)}`);
          return;
        }
      } catch {
        // Fall through to the agent landing route so the user never hits a dead end.
      }
      const projectParam = agent?.name ? `&project=${encodeURIComponent(agent.name)}` : "";
      navigate(`/?agent=${encodeURIComponent(agentId)}${projectParam}`);
    } finally {
      navigatingBackRef.current = false;
    }
  }, [agent?.name, agentId, navigate, serverConversationId]);

  const agentName = agent?.name ?? "Agent";
  const effectiveProjectId = projectId ?? agentId ?? "";
  const isOmni = agent?.builtin === "omni";
  const showTaskTray = Boolean(agentId) && (isTaskChat || focusedTask !== null);
  const trayTitle = focusedTask?.title ?? activeSession?.title ?? activeConv?.title ?? "Task";

  return (
    <div
      className="flex min-h-0 min-w-0 flex-1"
      data-testid={agentId ? "agent-workspace-host" : undefined}
      data-agent-id={agentId ?? undefined}
    >
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        {showTaskTray ? (
          <div className="shrink-0 px-3 pt-20 md:pt-12">
            <TaskFocusTray
              agentName={agentName}
              taskTitle={trayTitle}
              onBackToAgent={() => void handleBackToAgent()}
              className="rounded-lg border-b"
            />
          </div>
        ) : null}

        {agentId ? (
          <div
            data-testid="agent-tasks-mobile-bar"
            className={cn(
              "flex shrink-0 items-center justify-end gap-2 px-3 md:hidden",
              showTaskTray ? "pt-2" : "pt-20",
            )}
          >
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setMobilePanelOpen(true)}
              data-testid="agent-tasks-mobile-trigger"
              className="mobile-touch-target min-h-[44px] gap-1.5"
            >
              <ListTodoIcon aria-hidden="true" className="size-4" />
              <span>Goals &amp; Tasks</span>
            </Button>
          </div>
        ) : null}

        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          {urlAgentId && !isNewAgentLanding ? (
            <AgentThreadBootstrap
              agentId={urlAgentId}
              agentName={agent?.name ?? searchParams.get("project")?.trim() ?? "Agent"}
            />
          ) : null}
          {isNewAgentLanding ? <NewAgentLandingView /> : children}
        </div>
      </div>

      {agentId ? (
        desktopPanelOpen ? (
          <aside
            aria-label={`${agentName} goals and tasks`}
            data-testid="agent-workspace-panel"
            className="hidden md:flex md:w-80 md:shrink-0 md:flex-col md:border-l md:border-border md:bg-background md:pt-12 lg:w-96"
          >
            <div className="flex items-center justify-between border-b border-border/60 px-3 py-2">
              <span className="truncate text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                Goals &amp; Tasks
              </span>
              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                aria-label="Hide Goals & Tasks panel"
                data-testid="agent-tasks-collapse"
                onClick={() => setDesktopPanelOpen(false)}
              >
                <PanelRightCloseIcon aria-hidden="true" className="size-4" />
              </Button>
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto">
              <AgentTasksPanel
                agentId={agentId}
                projectId={effectiveProjectId}
                isOmni={isOmni}
                onOpenTask={(task) => {
                  void openGlobalTask(task, navigate, serverConversationId);
                }}
              />
            </div>
          </aside>
        ) : (
          <div className="hidden md:flex md:shrink-0 md:flex-col md:border-l md:border-border md:px-1.5 md:pt-12">
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              aria-label="Show Goals & Tasks panel"
              data-testid="agent-tasks-expand"
              onClick={() => setDesktopPanelOpen(true)}
              className="mt-2"
            >
              <PanelRightOpenIcon aria-hidden="true" className="size-4" />
            </Button>
          </div>
        )
      ) : null}

      {agentId ? (
        <MobilePanelDrawer
          open={mobilePanelOpen}
          title={`${agentName} — Goals & Tasks`}
          onClose={() => setMobilePanelOpen(false)}
          testId="agent-tasks-mobile-drawer"
        >
          <div className="min-h-0 flex-1 overflow-y-auto">
            <AgentTasksPanel
              agentId={agentId}
              projectId={effectiveProjectId}
              isOmni={isOmni}
              onOpenTask={(task) => {
                setMobilePanelOpen(false);
                void openGlobalTask(task, navigate, serverConversationId);
              }}
            />
          </div>
        </MobilePanelDrawer>
      ) : null}
    </div>
  );
}
