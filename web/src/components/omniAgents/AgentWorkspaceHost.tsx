// Thin workspace host for active Omni Agent conversations: mounts the pinned
// Goals + Tasks panel (`AgentTasksPanel`) beside desktop chat (and in a mobile
// drawer on phone) and renders `TaskFocusTray` (`<- Back to <agent>`) for task
// chats or task-focused threads so navigation never hits a dead end.
//
// Keeps a stable DOM tree around `children` whether or not `agentId` is loaded,
// so routed pages (including ChatPage) never remount when session labels arrive.

import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangleIcon,
  ListTodoIcon,
  PanelRightCloseIcon,
  PanelRightOpenIcon,
  SettingsIcon,
} from "lucide-react";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { SubagentTaskIndicator } from "@/components/composer/SubagentTaskIndicator";
import { AgentInternalsLink } from "@/components/omniAgents/AgentInternalsLink";
import { AgentLandingView } from "@/components/omniAgents/AgentLandingView";
import { AgentSettingsDialog } from "@/components/omniAgents/AgentSettingsDialog";
import { FocusedTaskDetailView } from "@/components/omniAgents/FocusedTaskDetailView";
import { NewAgentLandingView } from "@/components/omniAgents/NewAgentLandingView";
import { OmniChatViewContext } from "@/components/omniAgents/omniChatViewContext";
import { Button } from "@/components/ui/button";
import { useSession } from "@/hooks/useSession";
import { useLoadedConversation } from "@/hooks/useSidebarData";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { getOmniAgentSpend, omniAgentSpendQueryKey, spendSummary } from "@/lib/omniAgentExtrasApi";
import {
  agentOfChat,
  canEditOmniAgent,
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
import {
  clearTaskFocus,
  hideTaskDetail,
  hostTaskDetailInPanel,
  useFocusedTask,
  useTaskDetailShown,
} from "@/store/taskFocus";

function AgentThreadRedirect({ agentId }: { agentId: string }) {
  const navigate = useNavigate();
  const checkedForRef = useRef<string | null>(null);

  useEffect(() => {
    if (checkedForRef.current === agentId) return;
    checkedForRef.current = agentId;
    let cancelled = false;

    void (async () => {
      try {
        const existing = await getOmniAgentThread(agentId);
        if (!cancelled && existing.conversation_id) {
          navigate(`/c/${encodeURIComponent(existing.conversation_id)}`, { replace: true });
        }
      } catch {
        // Stay on AgentLandingView if thread lookup fails.
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [agentId, navigate]);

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
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [showInternals, setShowInternals] = useState(false);
  const navigatingBackRef = useRef(false);

  // Always return to the strict Omni-chat render allowlist when switching chats or agents.
  useEffect(() => {
    setShowInternals(false);
    setSettingsOpen(false);
  }, [serverConversationId, agentId]);

  const agentsQuery = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    enabled: agentId !== null,
  });

  const agent = useMemo(
    () => (agentId ? ((agentsQuery.data ?? []).find((a) => a.id === agentId) ?? null) : null),
    [agentId, agentsQuery.data],
  );

  const spendQuery = useQuery({
    queryKey: agentId ? omniAgentSpendQueryKey(agentId) : ["omni-agents", "spend", "none"],
    queryFn: ({ signal }) => getOmniAgentSpend(agentId!, signal),
    enabled: agentId !== null,
    staleTime: 10_000,
  });
  const spend = spendQuery.data;
  const budgetPaused = Boolean(spend?.over_limit);
  const canEditBudget = Boolean(agent && canEditOmniAgent(agent));

  const omniChatView = useMemo(
    () => ({
      isOmniAgentChat: agentId !== null,
      showInternals,
      setShowInternals,
      budgetPaused,
    }),
    [agentId, showInternals, budgetPaused],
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
  const taskDetailShown = useTaskDetailShown(serverConversationId);
  const showingTaskDetail = focusedTask !== null && taskDetailShown;
  const showTaskTray = Boolean(agentId) && (isTaskChat || focusedTask !== null);
  const trayTitle = focusedTask?.title ?? activeSession?.title ?? activeConv?.title ?? "Task";

  // If the desktop companion panel was collapsed when a task is opened, expand it
  // so the selected task's detail is immediately visible beside the conversation.
  useEffect(() => {
    if (showingTaskDetail) setDesktopPanelOpen(true);
  }, [showingTaskDetail]);

  const handleHideTaskDetail = useCallback(() => {
    if (serverConversationId) hideTaskDetail(serverConversationId);
  }, [serverConversationId]);

  return (
    <OmniChatViewContext.Provider value={omniChatView}>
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
              {serverConversationId ? (
                <div className="mr-auto flex items-center empty:hidden">
                  <SubagentTaskIndicator
                    conversationId={serverConversationId}
                    variant="mobile"
                    triggerTestId="agent-subagent-mobile-trigger"
                  />
                </div>
              ) : null}
              {agent ? (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setSettingsOpen(true)}
                  aria-label="Agent settings"
                  data-testid="agent-settings-mobile-trigger"
                  className="mobile-touch-target min-h-[44px] min-w-[44px] gap-1.5"
                >
                  <SettingsIcon aria-hidden="true" className="size-4" />
                  <span>Settings</span>
                </Button>
              ) : null}
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setMobilePanelOpen(true)}
                data-testid="agent-tasks-mobile-trigger"
                className="mobile-touch-target min-h-[44px] gap-1.5"
              >
                <ListTodoIcon aria-hidden="true" className="size-4" />
                <span>{showingTaskDetail ? "Task details" : "Goals & Tasks"}</span>
              </Button>
            </div>
          ) : null}

          {agentId && budgetPaused && spend ? (
            <div
              role="status"
              data-testid="agent-budget-paused-banner"
              className={cn("shrink-0 px-3", showTaskTray ? "pt-2" : "pt-2 md:pt-12")}
            >
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-foreground">
                <div className="flex min-w-0 items-start gap-2">
                  <AlertTriangleIcon
                    aria-hidden="true"
                    className="mt-0.5 size-4 shrink-0 text-amber-600 dark:text-amber-400"
                  />
                  <div className="min-w-0">
                    <div className="font-medium">
                      Monthly spend limit reached · {spendSummary(spend)}
                    </div>
                    <p className="m-0 text-muted-foreground">
                      New chat messages and tasks for {agentName} are paused until you raise the
                      limit or wait until next month.
                    </p>
                  </div>
                </div>
                {canEditBudget ? (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => setSettingsOpen(true)}
                    data-testid="agent-budget-paused-raise-limit"
                    className="min-h-[36px] shrink-0 text-xs"
                  >
                    Raise limit in Agent settings
                  </Button>
                ) : null}
              </div>
            </div>
          ) : null}

          <div className="flex min-h-0 min-w-0 flex-1 flex-col">
            {urlAgentId && !isNewAgentLanding ? <AgentThreadRedirect agentId={urlAgentId} /> : null}
            {isNewAgentLanding ? (
              <NewAgentLandingView />
            ) : urlAgentId ? (
              <AgentLandingView
                agentId={urlAgentId}
                agent={agent}
                fallbackName={searchParams.get("project")?.trim() || "Agent"}
              />
            ) : (
              children
            )}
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
                  {showingTaskDetail ? "Task details" : "Goals & Tasks"}
                </span>
                <div className="flex items-center gap-1">
                  {agent ? (
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-xs"
                      aria-label="Agent settings"
                      title="Agent settings"
                      data-testid="agent-settings-trigger"
                      onClick={() => setSettingsOpen(true)}
                    >
                      <SettingsIcon aria-hidden="true" className="size-4" />
                    </Button>
                  ) : null}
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
              </div>
              <div className="min-h-0 flex-1 overflow-y-auto">
                {showingTaskDetail && focusedTask ? (
                  <FocusedTaskDetailView
                    task={focusedTask}
                    agentId={agentId}
                    agentName={agentName}
                    conversationId={serverConversationId}
                    onBackToList={handleHideTaskDetail}
                  />
                ) : (
                  <AgentTasksPanel
                    agentId={agentId}
                    projectId={effectiveProjectId}
                    isOmni={isOmni}
                    onOpenTask={(task) => {
                      void openGlobalTask(task, navigate, serverConversationId);
                    }}
                  />
                )}
              </div>
              {agent ? (
                <div className="shrink-0 border-t border-border/60 px-3 py-1.5">
                  <AgentInternalsLink
                    agent={agent}
                    label={showInternals ? "Hide internals" : "Open internals"}
                    onOpen={() => setShowInternals((current) => !current)}
                  />
                </div>
              ) : null}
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
            title={
              showingTaskDetail ? `${agentName} — Task details` : `${agentName} — Goals & Tasks`
            }
            onClose={() => setMobilePanelOpen(false)}
            testId="agent-tasks-mobile-drawer"
          >
            <div className="min-h-0 flex-1 overflow-y-auto">
              {showingTaskDetail && focusedTask ? (
                <FocusedTaskDetailView
                  task={focusedTask}
                  agentId={agentId}
                  agentName={agentName}
                  conversationId={serverConversationId}
                  onBackToList={handleHideTaskDetail}
                  onBackToChat={() => setMobilePanelOpen(false)}
                />
              ) : (
                <AgentTasksPanel
                  agentId={agentId}
                  projectId={effectiveProjectId}
                  isOmni={isOmni}
                  onOpenTask={(task) => {
                    void openGlobalTask(task, navigate, serverConversationId);
                  }}
                />
              )}
            </div>
            {agent ? (
              <div className="shrink-0 border-t border-border/60 px-3 py-1.5">
                <AgentInternalsLink
                  agent={agent}
                  label={showInternals ? "Hide internals" : "Open internals"}
                  onOpen={() => setShowInternals((current) => !current)}
                />
              </div>
            ) : null}
          </MobilePanelDrawer>
        ) : null}

        <AgentSettingsDialog agent={agent} open={settingsOpen} onOpenChange={setSettingsOpen} />
      </div>
    </OmniChatViewContext.Provider>
  );
}
