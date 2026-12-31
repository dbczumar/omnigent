// A ticket's detail beside the board: its description, open ask, labels, roles and
// sessions, related tickets and activity. Editors edit, move, label and comment;
// everyone else reads.

import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ComponentProps,
  type FormEvent,
  type KeyboardEvent,
  type RefObject,
  type ReactNode,
} from "react";
import { createPortal, flushSync } from "react-dom";
import {
  useInfiniteQuery,
  useIsMutating,
  useMutation,
  useMutationState,
  useQueries,
  useQuery,
  useQueryClient,
  type MutationKey,
} from "@tanstack/react-query";
import { RotateCcwIcon } from "lucide-react";
import { useChangeStatusByItem } from "@/components/pendingChange/changeStatus";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { PopoverAnchor } from "@/components/ui/popover";
import { Spinner } from "@/components/ui/spinner";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useIsMobileViewport } from "@/hooks/useIsMobileViewport";
import { useViewerId } from "@/hooks/useViewerId";
import { useWorkspaceDraftOwner } from "@/lib/workspaceDraftOwner";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { canReturnFocusTo } from "@/lib/focusReturn";
import {
  isComposerAltNewlineKey,
  isComposerSendKey,
  readSubmitWithModEnter,
} from "@/lib/composerSendShortcutPreferences";
import { insertComposerText } from "@/lib/composerText";
import { isImeCompositionKeyEvent } from "@/lib/ime";
import {
  commentOnTicket,
  approveTicketSignOff,
  canEditBoard,
  getFactorySettings,
  listTicketEvents,
  type TicketAsk,
  reassignTicketOwner,
  canManageShares,
  type TicketOwnerChange,
  type TicketSignOffSubmission,
  factoryKeys,
  listTicketSessions,
  updateTicket,
  writeErrorMessage,
  type FactoryStage,
  type FactoryWorkRules,
  type Ticket,
  type TicketEdit,
  type ProjectIdentity,
} from "@/lib/factoryApi";
import { isSupersededWrite } from "@/lib/supersededWrite";
import { activeStages, endStages, isEndStage, stageOutcome } from "@/lib/factoryStages";
import { isLastingRefusal } from "@/lib/queryRetry";
import { ApiError } from "@/lib/sessionsApi";
import { factoryUpdatesSocket } from "@/lib/sessionUpdatesSocket";
import { Link, useNavigate, useSearchParams } from "@/lib/routing";
import { getProject, projectByIdKey } from "@/lib/projectsApi";
import { projectHomePath, projectTicketPanelSearch } from "./projectHomeNavigation";
import { useTicketDetailLive } from "./useTicketDetailLive";
import { cn } from "@/lib/utils";
import { formatTargetDate } from "@/shell/agentTasks/taskDates";
import { type TaskState, taskState } from "@/shell/agentTasks/taskState";
import { SessionUpdatedLabel } from "@/shell/sessionRowMeta";
import { FactoryTicketCancel, FactoryTicketCancelButton } from "./FactoryTicketCancel";
import {
  TaskStateMoveLabel,
  ticketStateMoves,
  ticketStateMutationKey,
  useTicketStateMove,
} from "./ticketStateMoves";
import { TaskStateIcon, type RowState } from "@/pages/globalTasks/TaskStateIcon";
import { CopyTicketLinkButton, FactoryRelatedTickets } from "./FactoryRelatedTickets";
import { RoleMentionTextarea } from "./FactoryRoleMentions";
import { StageIcon } from "./FactoryStageAppearance";
import {
  ActivityAgentActorContext,
  type ActivityAgentActor,
  FactoryTicketActivity,
  parseEventPosition,
} from "./FactoryTicketActivity";
import { isTicketPriority, TicketPriorityPicker } from "./FactoryTicketPriority";
import { useInitialUnreadPosition } from "./FactoryTicketUnreadDivider";
import {
  FactoryTicketAttachments,
  factoryTicketAttachmentsOptions,
} from "./FactoryTicketAttachments";
import { BudgetAskSpend, FactoryTaskCost } from "./FactoryTaskCost";
import { FactoryAvatar, PHONE_AVATAR_CLASS } from "./FactoryAvatar";
import { FactoryTicketDecision, storedQuestionMayBeCut } from "./FactoryTicketDecisionPanel";
import { askNeedsViewer } from "./factoryTicketDecision";
import { FactoryTicketWaitCard } from "./FactoryTicketWaitCard";
import { askCommentText } from "./factoryTicketEvents";
import {
  factoryTicketActivityOptions,
  getTrustedTicketActivityEvents,
  useLoadedTicketEvents,
} from "./useFactoryTicketActivity";
import type { ActivityData } from "./ticketActivityPages";
import { TaskSubtasks } from "@/shell/agentTasks/TaskSubtasks";
import { AgentMark } from "@/pages/globalTasks/AgentMark";
import { sourceFromLabels, TaskSourceDetail } from "@/pages/globalTasks/TaskSourceMark";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import {
  getTaskSubtasks,
  globalTaskKeys,
  isBoardBookkeeping,
  type Subtask,
  type TaskHandOff,
  taskSubtaskKeys,
} from "@/lib/globalTasksApi";
import type { FocusedTaskRef } from "@/lib/taskFocusHint";
import { factoryTicketPath } from "@/lib/factoryTicketReferences";
import { FactoryTicketSignOffs } from "./FactoryTicketSignOffs";
import { FactoryTicketFinalResult } from "./FactoryTicketFinalResult";
import {
  TicketAssigneePicker,
  TicketLabelChips,
  TicketLabelEditor,
} from "./FactoryTicketLabelControls";
import {
  AGENT_BOOKKEEPING_LABELS,
  ASSIGNEE_LABEL,
  ESCALATES_TO_LABEL,
  HANDED_TO_LABEL,
  TARGET_DATE_LABEL,
  TASK_PROJECT_LABEL,
  WAITING_LABEL,
  assigneeIsRole,
  briefForViewer,
  labelWithKindName,
  latestUpdateMayBeCut,
  personLabel,
  personName,
  plainBrief,
  slackSource,
  ticketAssignee,
} from "./factoryTicketLabels";
import { FactoryTicketLayout } from "./FactoryTicketLayout";
import { ProjectLinkCreate } from "./ProjectLinks";
import {
  FactoryTicketTitle,
  FactoryTicketDescription,
  type TicketEditField,
} from "./FactoryTicketInlineEditor";
import {
  FactoryTicketPullRequests,
  factoryTicketPullRequestsOptions,
  refreshTicketPullRequests,
  useLoadedTicketPullRequests,
} from "./FactoryTicketPullRequests";
import { FactoryTicketRoles, useFactoryIdentities, useSessionReadable } from "./FactoryTicketRoles";
import {
  clearSentFactoryDrafts,
  dropFactoryDrafts,
  factoryDraftSender,
  useFactoryDraft,
  useFactoryDraftValue,
  type FactoryDraftSender,
} from "./factoryTicketDrafts";

import { factoryTicketQuery } from "./factoryTicketQuery";

import { FactoryTicketOwner } from "./FactoryTicketOwner";
import { FactoryTicketMediaEditor, useFactoryTicketMedia } from "./FactoryTicketMediaEditor";
import { TicketFileLevel } from "./FactoryTicketFileLink";
import { LEVEL_EDIT, LEVEL_READ } from "@/lib/permissionsApi";

import { ticketMediaEditorText, replaceTicketMediaText } from "./factoryTicketMediaFormat";
import { FactoryTicketNumberCopy, factoryTicketNumberWithFallback } from "./FactoryTicketNumber";
import { currentBriefWording } from "@/shell/agentTasks/taskBriefWording";

const NO_RELATED: string[] = [];
const NO_ROLES: ProjectIdentity[] = [];

interface PullRequestAttachmentVariables {
  url: string;
  sender: FactoryDraftSender;
}

interface TicketPanelLayoutProps {
  boardHref: string;
  expanded: boolean;
  onExpandedChange: (expanded: boolean) => void;
  onClose: () => void;
  /** Set in an agent's chat, which has no board around the panel; see FactoryTicketLayout. */
  backLabel?: string;
}

/** The Tasks list's icon for a task's detail state, so the detail reads as the row did. */
function rowStateOfTask(state: TaskState): RowState {
  if (state === "Waiting on you") return "needs-you";
  if (state === "Done") return "done";
  if (state === "Canceled") return "canceled";
  return state === "To do" ? "to-do" : "in-progress";
}

export function FactoryTicketPanel(props: ComponentProps<typeof FactoryTicketPanelBody>) {
  const level = props.permissionLevel ?? (props.canEdit ? LEVEL_EDIT : LEVEL_READ);
  return (
    <TicketFileLevel.Provider value={level}>
      <FactoryTicketPanelBody {...props} />
    </TicketFileLevel.Provider>
  );
}

function FactoryTicketPanelBody({
  projectId,
  ticketId,
  kinds,
  stages,
  stageSettingsFingerprint,
  canEdit,
  ownerHandoffsAvailable = false,
  activityPaused = false,
  returnFocusSessionId = null,
  onFocusReturned,
  onAvailabilityChange,
  permissionLevel,
  agent = null,
  listedState,
  listedHandOff,
  onOpenTicket,
  titleAction,
  ...layout
}: {
  projectId: string;
  ticketId: string;
  kinds?: FactoryWorkRules["kinds"];
  stages: FactoryStage[];
  stageSettingsFingerprint?: string;
  canEdit: boolean;
  ownerHandoffsAvailable?: boolean;
  /** While a chat covers the ticket, its activity unmounts, so nothing marks it read. */
  activityPaused?: boolean;
  /** The role chat just closed, whose card takes focus back. */
  returnFocusSessionId?: string | null;
  onFocusReturned?: () => void;
  onAvailabilityChange?: (available: boolean) => void;
  permissionLevel?: number;
  /**
   * Set when the ticket is a task opened in its agent's chat. The agent's roles and sessions are
   * its internals there, so the agent stands in for them, and closing goes back to its tasks.
   */
  agent?: OmniAgent | null;
  /** For a task, the state its row in the agent's Tasks list shows, when it's listed. */
  listedState?: TaskState;
  /** For a handed-off task, where its row in the Tasks list says the hand-off stands. */
  listedHandOff?: TaskHandOff | null;
  /** Opens another ticket in this panel's place; without it, a ticket opens on the board. */
  onOpenTicket?: (ticket: FocusedTaskRef) => void;
  /** Shown under the title, such as a task's way into its own chat. */
  titleAction?: ReactNode;
} & TicketPanelLayoutProps) {
  const client = useQueryClient();
  const [attachmentContainer] = useState(() => document.createElement("div"));
  const attachmentFocus = useRef<HTMLElement | null>(null);
  const placeAttachments = useCallback(
    (target: HTMLDivElement | null) => {
      const active = document.activeElement;
      if (active instanceof HTMLElement && attachmentContainer.contains(active))
        attachmentFocus.current = active;
      if (!target) return;
      // React owns the portal's children; only its otherwise-empty host moves between columns.
      target.appendChild(attachmentContainer);
      const pendingFocus = attachmentFocus.current;
      if (!pendingFocus) return;
      queueMicrotask(() => {
        if (attachmentFocus.current !== pendingFocus) return;
        attachmentFocus.current = null;
        const currentFocus = document.activeElement;
        if (currentFocus && currentFocus !== document.body && currentFocus !== pendingFocus) return;
        if (!canReturnFocusTo(pendingFocus)) return;
        pendingFocus.focus({ preventScroll: true });
      });
    },
    [attachmentContainer],
  );
  const [search, setSearch] = useSearchParams();
  const navigate = useNavigate();
  // Roles and sessions are the board's; a chat about the task reads its activity instead.
  const inChat = layout.backLabel !== undefined;
  const agentActor = useMemo<ActivityAgentActor | null>(
    () =>
      agent && {
        name: agent.name,
        avatar: <AgentMark icon={agent.icon} builtin={agent.builtin} className="size-5" />,
      },
    [agent],
  );
  const openSubtask = (subtask: AskingTicket) => {
    if (onOpenTicket)
      onOpenTicket({
        projectId: subtask.project_id,
        ticketId: subtask.ticket_id,
        number: subtask.number,
        title: subtask.title ?? "",
      });
    else if (subtask.project_id === projectId)
      setSearch(new URLSearchParams(projectTicketPanelSearch(subtask.ticket_id, search)));
    else if (subtask.number) navigate(factoryTicketPath(subtask.project_id, `T-${subtask.number}`));
    else
      navigate(
        `/projects/${encodeURIComponent(subtask.project_id)}${projectTicketPanelSearch(subtask.ticket_id)}`,
      );
  };
  // A role chat can change data while ticket activity is paused.
  // Refresh the ticket, attachments, linked pull requests and statuses on return.
  const wasPaused = useRef(activityPaused);
  useEffect(() => {
    if (wasPaused.current && !activityPaused) {
      void client.invalidateQueries({
        queryKey: factoryKeys.ticket(projectId, ticketId),
        exact: true,
      });
      void client.invalidateQueries({
        queryKey: factoryKeys.ticketAttachments(projectId, ticketId),
        exact: true,
      });
      void refreshTicketPullRequests(client, projectId, ticketId);
    }
    wasPaused.current = activityPaused;
  }, [activityPaused, client, projectId, ticketId]);
  const editor = useTicketEditor(projectId, ticketId, canEdit && !activityPaused);
  const viewerId = useViewerId();
  const identities = useFactoryIdentities(projectId);
  const loadedEvents = useLoadedTicketEvents(projectId, ticketId);
  const linkedPullRequests = useLoadedTicketPullRequests(projectId, ticketId);
  const [scrollRequest, setScrollRequest] = useState<{ position: number; count: number } | null>(
    null,
  );
  const assigneeLabelId = useId();
  const ownerReloadKey = factoryKeys.ticketOwnerReload(projectId, ticketId);
  const ownerWrite = useTicketWrite(projectId, ticketId, async (change: TicketOwnerChange) => {
    try {
      return await reassignTicketOwner(projectId, ticketId, change);
    } catch (error) {
      if (error instanceof ApiError && error.status === 409)
        client.setQueryData(ownerReloadKey, error);
      throw error;
    }
  });
  const labelWrite = useTicketWrite(projectId, ticketId, (changes: TicketEdit) =>
    updateTicket(projectId, ticketId, changes),
  );
  const priorityWrite = useTicketWrite(projectId, ticketId, (changes: TicketEdit) =>
    updateTicket(projectId, ticketId, changes),
  );
  const assigneeWrite = useTicketWrite(projectId, ticketId, (changes: TicketEdit) =>
    updateTicket(projectId, ticketId, changes),
  );
  // A task's State and its header's Cancel write through one move, so the panel's other stage
  // moves wait for it, and a cancel from either place is worded the same.
  const stateMove = useTicketStateMove(projectId, ticketId);
  const [stateCancelOpen, setStateCancelOpen] = useState(false);
  // Choosing Canceled hands focus to its confirm, rather than back to the picker's trigger.
  const stateCancelHandOff = useRef(false);
  const answer = useTicketWrite(projectId, ticketId, (text: string) =>
    commentOnTicket(projectId, ticketId, text),
  );
  const signOff = useTicketWrite(projectId, ticketId, (submission: TicketSignOffSubmission) =>
    approveTicketSignOff(projectId, ticketId, submission),
  );
  const attachKey = [...factoryKeys.ticket(projectId, ticketId), "attach-pull-request"];
  const attachWrite = useTicketWrite(
    projectId,
    ticketId,
    ({ url }: PullRequestAttachmentVariables) =>
      updateTicket(projectId, ticketId, { outputs: [{ type: "pull_request", url }] }),
    {
      mutationKey: attachKey,
      onDone: ({ url, sender }) =>
        clearSentFactoryDrafts(projectId, ticketId, { pullRequestUrl: url }, sender),
    },
  );
  const attaching = useIsMutating({ mutationKey: attachKey }) > 0;
  const attachmentResult = useMutationState({
    filters: { mutationKey: attachKey, exact: true },
    select: (mutation) => ({
      error: mutation.state.status === "error" ? mutation.state.error : undefined,
      variables: mutation.state.variables as PullRequestAttachmentVariables | undefined,
    }),
  }).at(-1);
  async function attachPullRequest(url: string): Promise<boolean> {
    if (!canEdit || client.isMutating({ mutationKey: attachKey }) > 0) return false;
    await attachWrite.mutateAsync({ url, sender: factoryDraftSender() });
    return true;
  }
  // Description file paths open in the Lead's workspace once a read of its session
  // succeeds; a refusal or deletion unbinds them, a transient failure doesn't.
  const leadId = identities.data?.data.find((role) => role.is_lead)?.active_session_id ?? null;
  const leadSessionId = useSessionReadable(leadId) ? leadId : null;
  const { setEditing, setTitle, setDescription, changeStage } = editor;
  // A state move in flight is a stage move too, so the other ways to move the ticket wait for it.
  const stateMoving =
    useIsMutating({ mutationKey: ticketStateMutationKey(projectId, ticketId) }) > 0;
  const writePending = editor.writePending || stateMoving;
  const removalRevision = useRef(0);
  const ticketKey = `${projectId}:${ticketId}`;
  const [opening, setOpening] = useState(() => ({ key: ticketKey, at: Date.now() }));
  if (opening.key !== ticketKey) setOpening({ key: ticketKey, at: Date.now() });
  const [removedKey, setRemovedKey] = useState<string | null>(null);
  const unavailable = removedKey === ticketKey;
  useEffect(() => {
    return factoryUpdatesSocket.subscribe((frame) => {
      if (
        frame.type === "ticket_removed" &&
        frame.project_id === projectId &&
        frame.ticket_id === ticketId
      ) {
        removalRevision.current += 1;
        // Disable the query before shared draft notifications can render it again.
        flushSync(() => setRemovedKey(`${projectId}:${ticketId}`));
        dropFactoryDrafts(projectId, ticketId);
        setEditing(false);
        setTitle(null);
        setDescription(null);
        // Details can still be loading before activity subscribes.
        client.removeQueries({ queryKey: factoryKeys.ticket(projectId, ticketId) });
      }
    });
  }, [projectId, ticketId, client, setEditing, setTitle, setDescription]);
  const ticketQuery = useQuery({
    ...factoryTicketQuery(client, projectId, ticketId),
    enabled: !unavailable,
  });
  useEffect(() => {
    if (!ticketId || !ticketQuery.isPending || unavailable) return;
    // Sections that join a prefetch inherit its retry, so the options carry it: only
    // transient errors retry, and a denied ticket costs one attempt per read.
    void client.prefetchInfiniteQuery(factoryTicketAttachmentsOptions(projectId, ticketId));
    void client.prefetchInfiniteQuery(factoryTicketPullRequestsOptions(projectId, ticketId));
  }, [client, projectId, ticketId, ticketQuery.isPending, unavailable]);
  const info = useServerInfo();
  const activityTarget = parseEventPosition(search.get("event"));
  const loadsOlder = info !== "loading" && info.factory_ticket_events_newest_first === true;
  const incremental = info !== "loading" && info.ticket_activity_push === true;
  const activityReady = info !== "loading" && !activityPaused && activityTarget === null;
  useTicketDetailLive(
    projectId,
    ticketId,
    ticketQuery.data?.last_position,
    incremental && !unavailable,
  );
  useEffect(() => {
    if (!ticketId || !ticketQuery.isPending || unavailable || !activityReady) return;
    void client.prefetchInfiniteQuery(
      factoryTicketActivityOptions(client, projectId, ticketId, loadsOlder, incremental),
    );
  }, [
    client,
    projectId,
    ticketId,
    ticketQuery.isPending,
    unavailable,
    activityReady,
    loadsOlder,
    incremental,
  ]);
  const updateDescriptionMedia = (update: (current: string) => string) =>
    ticketQuery.data && editor.change(ticketQuery.data, "description", update);
  const descriptionMedia = useFactoryTicketMedia(
    projectId,
    ticketId,
    "description",
    updateDescriptionMedia,
  );
  const accessLost = isLastingRefusal(ticketQuery.error);
  useEffect(() => {
    if (accessLost) setEditing(false);
  }, [accessLost, setEditing]);
  useEffect(() => {
    if (accessLost || unavailable) onAvailabilityChange?.(false);
    else if (ticketQuery.isSuccess) onAvailabilityChange?.(true);
  }, [accessLost, unavailable, ticketQuery.isSuccess, onAvailabilityChange]);
  const commentBox = useRef<HTMLTextAreaElement>(null);
  const ticket = unavailable || accessLost ? undefined : ticketQuery.data;
  const ask = ticket?.ask;
  const loadedAskText =
    typeof ask?.position === "number" ? askCommentText(loadedEvents, ask.position) : null;
  const askKey = JSON.stringify([ticketKey, ask?.position, ask?.raised_at, ask?.question]);
  // Retain only the readable ticket's current ask text when historical window pages expire.
  const [retainedAsk, setRetainedAsk] = useState({ key: askKey, text: loadedAskText });
  if (retainedAsk.key !== askKey || (loadedAskText !== null && loadedAskText !== retainedAsk.text))
    setRetainedAsk({ key: askKey, text: loadedAskText });
  const fullAskText = loadedAskText ?? (retainedAsk.key === askKey ? retainedAsk.text : null);
  if (!ticket) {
    return (
      <FactoryTicketLayout title="Ticket" {...layout}>
        {() =>
          ticketQuery.isError || unavailable ? (
            <div role="alert" className="flex flex-col items-start gap-2 text-sm">
              <span className="text-muted-foreground">Couldn’t load this ticket.</span>
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  const revision = removalRevision.current;
                  void ticketQuery.refetch().then((result) => {
                    if (result.isSuccess && removalRevision.current === revision)
                      setRemovedKey((current) => (current === ticketKey ? null : current));
                  });
                }}
              >
                Try again
              </Button>
            </div>
          ) : (
            <Spinner className="size-5 text-muted-foreground" aria-label="Loading ticket" />
          )
        }
      </FactoryTicketLayout>
    );
  }
  const stage = stages.find((candidate) => candidate.id === ticket.stage_id);
  // Reopen moves a finished ticket to the first active stage, where tickets start.
  const reopenTo = activeStages(stages)[0];
  const outcome = stageOutcome(stages, stage);
  // A server without outcomes ends tickets in its last stage, which reads as finished too.
  // Without the Tasks list's row, the board's first stage is where an unpicked task waits, so
  // it reads To do there rather than the stage-only default of In progress.
  const ticketState = taskState(
    ticket,
    outcome === "done" && stage ? { ...stage, is_complete: true } : stage,
    viewerId,
    undefined,
    stage !== undefined && stage.id === reopenTo?.id ? false : undefined,
  );
  // The Tasks list knows more (whether it started, whether it's asked), but the ticket's own
  // stage wins once it's finished or reopened and the list hasn't caught up.
  const listedFinished = listedState === "Done" || listedState === "Canceled";
  const shownState =
    listedState === undefined || outcome !== null || listedFinished ? ticketState : listedState;
  // The same moves the Tasks row's menu lists, so the State picker and the row always agree.
  const stateMoves = ticketStateMoves(
    { stageId: ticket.stage_id, requestedBy: ticket.requested_by },
    stages,
    viewerId,
    canEdit,
  );
  const cancelMove = stateMoves.find((move) => move.kind === "cancel");
  const cancelStage = stages.find((candidate) => candidate.id === cancelMove?.stageId);
  const reopenMove = stateMoves.find((move) => move.kind === "reopen");
  function moveFromState(stageId: string) {
    const move = stateMoves.find((candidate) => candidate.stageId === stageId);
    if (move?.kind === "cancel") {
      stateCancelHandOff.current = true;
      setStateCancelOpen(true);
    } else stateMove.mutate({ stageId });
  }
  const { title, description } = editor.fields(ticket);
  const titleError = editor.error("title");
  const descriptionError = editor.error("description");
  function save(event: FormEvent) {
    event.preventDefault();
    if (canEdit && ticket && !descriptionMedia.isBlocked() && description.length <= 3000)
      editor.save(ticket, "description");
  }
  const barPrefix = factoryTicketNumberWithFallback(ticket.number, stage?.name ?? ticket.stage_id);
  // The Assignee picker already shows who has the ticket, so the labels row leaves it out.
  const targetDate = ticket.labels.find((label) => label.key === TARGET_DATE_LABEL)?.value?.trim();
  const escalationPerson = ticket.escalation?.person;
  // A task's detail names each person once: rows that would only say "you" again are left out.
  const isViewerOnTask = (person: string | null | undefined) =>
    Boolean(agent) && viewerId !== null && person === viewerId;
  // In its agent's chat, a task held by one of the agent's roles, or by no one, is the agent's.
  const assigneeLabel = ticketAssignee(ticket.labels);
  const slack = slackSource(ticket.labels);
  // The server's source object when it sends one; a ticket's labels record it otherwise.
  const source = ticket.source ?? sourceFromLabels(ticket.labels);
  const agentAssignee =
    agent &&
    (!assigneeLabel ||
      (identities.data?.data ?? NO_ROLES).some((role) => assigneeIsRole(assigneeLabel, role)))
      ? agent
      : null;
  const handedTo = ticket.labels.find((label) => label.key === HANDED_TO_LABEL)?.value?.trim();
  // The wait the hand-off itself set says what the Handed to row does; any other wait is news.
  const handOffWait = Boolean(
    handedTo &&
    ticket.labels.some(
      (label) =>
        label.key === WAITING_LABEL && label.value.trim() === `on ${handedTo}, which does it`,
    ),
  );
  // A task realized through a project names it by its id; the Project row shows its name.
  const taskProjectId = ticket.labels
    .find((label) => label.key === TASK_PROJECT_LABEL)
    ?.value?.trim()
    .toLowerCase();
  const taskProjectRef =
    taskProjectId && /^[0-9a-f]{32}$/.test(taskProjectId) ? taskProjectId : null;
  // These show as their own rows, and an agent's bookkeeping isn't the person's to read, as on
  // the cards; the recorded-wait line says what a wait is for. The label editor still edits them.
  const rowLabels = ticket.labels
    .filter(
      (label) =>
        label.key !== ASSIGNEE_LABEL &&
        !(label.key === TARGET_DATE_LABEL && targetDate) &&
        !(ticket.escalation && label.key === ESCALATES_TO_LABEL) &&
        !AGENT_BOOKKEEPING_LABELS.has(label.key) &&
        label.key !== WAITING_LABEL &&
        !(taskProjectRef && label.key === TASK_PROJECT_LABEL),
    )
    .map((label) => labelWithKindName(label, kinds));
  const attachments = (
    <FactoryTicketAttachments
      projectId={projectId}
      ticketId={ticketId}
      openedAt={opening.at}
      canEdit={canEdit}
      level={permissionLevel}
      {...(agent && { title: "Files it made", emptyText: "No files yet." })}
    />
  );
  const properties = (twoColumns: boolean) => (
    <>
      <section aria-label="Ticket details" className="w-full">
        <dl className="flex flex-wrap items-center gap-x-3 gap-y-2 text-sm group-data-[columns=2]/ticket:grid group-data-[columns=2]/ticket:grid-cols-[auto_minmax(0,1fr)] group-data-[columns=2]/ticket:gap-y-3">
          {/* A task's requester sees its state, as on the Tasks page; the stage is the agent's. */}
          {agent ? (
            <div className="flex min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
              <dt className="text-muted-foreground">State</dt>
              <dd data-testid="factory-ticket-task-state" className="flex min-w-0 items-center">
                {canEdit && stateMoves.length > 0 ? (
                  // The person's only moves are to finish it, cancel it or reopen it; the board's
                  // stages are the agent's own workflow, so they never list here.
                  <FactoryTicketCancel
                    projectId={projectId}
                    ticketId={ticketId}
                    cancelStageId={cancelStage?.id ?? null}
                    open={stateCancelOpen}
                    onOpenChange={setStateCancelOpen}
                  >
                    <PopoverAnchor asChild>
                      <span className="flex min-w-0 flex-1">
                        <Select
                          value={ticket.stage_id}
                          disabled={writePending}
                          onValueChange={moveFromState}
                        >
                          <SelectTrigger aria-label="State" size="sm" className="min-w-0 flex-1">
                            <SelectValue>
                              <span className="flex min-w-0 items-center gap-1.5">
                                <TaskStateIcon state={rowStateOfTask(shownState)} />
                                <span className="truncate">{shownState}</span>
                              </span>
                            </SelectValue>
                          </SelectTrigger>
                          <SelectContent
                            position="popper"
                            side="bottom"
                            align="start"
                            onCloseAutoFocus={(event) => {
                              if (!stateCancelHandOff.current) return;
                              stateCancelHandOff.current = false;
                              event.preventDefault();
                            }}
                          >
                            {stateMoves.some((move) => move.kind !== "reopen") && (
                              <SelectGroup>
                                <SelectLabel>Finish as</SelectLabel>
                                {stateMoves
                                  .filter((move) => move.kind !== "reopen")
                                  .map((move) => (
                                    <SelectItem key={move.kind} value={move.stageId}>
                                      <TaskStateMoveLabel
                                        kind={move.kind}
                                        name={move.kind === "done" ? "Done" : "Canceled"}
                                      />
                                    </SelectItem>
                                  ))}
                              </SelectGroup>
                            )}
                            {reopenMove !== undefined && (
                              <SelectGroup>
                                <SelectItem value={reopenMove.stageId}>
                                  <TaskStateMoveLabel kind="reopen" name="Reopen" />
                                </SelectItem>
                              </SelectGroup>
                            )}
                          </SelectContent>
                        </Select>
                      </span>
                    </PopoverAnchor>
                  </FactoryTicketCancel>
                ) : (
                  <span className="flex min-w-0 items-center gap-1.5">
                    <TaskStateIcon state={rowStateOfTask(shownState)} />
                    <span className="truncate">{shownState}</span>
                  </span>
                )}
              </dd>
            </div>
          ) : (
            <div className="flex min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
              <dt className="sr-only group-data-[columns=2]/ticket:not-sr-only group-data-[columns=2]/ticket:text-muted-foreground">
                Stage
              </dt>
              <dd data-testid="factory-ticket-stage" className="flex min-w-0 items-center gap-2">
                {canEdit ? (
                  <Select
                    value={ticket.stage_id}
                    disabled={writePending}
                    onValueChange={(value) => changeStage.mutate(value)}
                  >
                    <SelectTrigger aria-label="Stage" size="sm" className="min-w-0 flex-1">
                      <SelectValue>
                        <span className="flex min-w-0 items-center gap-1.5">
                          <StageIcon stage={stage} />
                          <span className="truncate">{stage?.name ?? ticket.stage_id}</span>
                        </span>
                      </SelectValue>
                    </SelectTrigger>
                    <SelectContent position="popper" side="bottom" align="start">
                      {activeStages(stages).length > 0 && (
                        <SelectGroup>
                          {activeStages(stages).map((candidate) => (
                            <SelectItem key={candidate.id} value={candidate.id}>
                              <StageIcon stage={candidate} />
                              {candidate.name}
                            </SelectItem>
                          ))}
                        </SelectGroup>
                      )}
                      {endStages(stages).length > 0 && (
                        <SelectGroup>
                          <SelectLabel>Finish as</SelectLabel>
                          {endStages(stages).map((candidate) => (
                            <SelectItem key={candidate.id} value={candidate.id}>
                              <StageIcon stage={candidate} />
                              {candidate.name}
                            </SelectItem>
                          ))}
                        </SelectGroup>
                      )}
                    </SelectContent>
                  </Select>
                ) : (
                  <Badge variant="outline">
                    <StageIcon stage={stage} />
                    {stage?.name ?? ticket.stage_id}
                  </Badge>
                )}
                {canEdit && reopenTo !== undefined && isEndStage(stages, stage) && (
                  <Button
                    size="sm"
                    variant="outline"
                    className="shrink-0"
                    disabled={writePending}
                    title={`Move back to ${reopenTo.name}`}
                    onClick={() => changeStage.mutate(reopenTo.id)}
                  >
                    <RotateCcwIcon aria-hidden /> Reopen
                  </Button>
                )}
              </dd>
            </div>
          )}
          {isTicketPriority(ticket.priority) && (
            <div className="flex min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
              <dt className="sr-only group-data-[columns=2]/ticket:not-sr-only group-data-[columns=2]/ticket:text-muted-foreground">
                Priority
              </dt>
              <dd className="min-w-0">
                <TicketPriorityPicker
                  key={ticketKey}
                  ticketId={ticketId}
                  priority={ticket.priority}
                  canEdit={canEdit}
                  manager={canManageShares(permissionLevel ?? (canEdit ? LEVEL_EDIT : LEVEL_READ))}
                  active={!activityPaused}
                  write={priorityWrite}
                />
              </dd>
            </div>
          )}
          {typeof ticket.completed_at === "number" && (
            <div className="flex min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
              <dt className="text-muted-foreground">Finished</dt>
              <dd data-testid="factory-ticket-finished">
                <SessionUpdatedLabel updatedAt={ticket.completed_at} />
              </dd>
            </div>
          )}
          {/* The label takes the picker's height, so it centers on it and stays there above an error. */}
          <div className="group/assignee flex min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
            <dt
              id={assigneeLabelId}
              className="self-start text-muted-foreground group-has-[[data-slot=select-trigger]]/assignee:leading-7"
            >
              Assignee
            </dt>
            <dd data-testid="factory-ticket-assignee" className="min-w-0">
              {agentAssignee ? (
                <span className="flex min-w-0 items-center gap-1.5">
                  <AgentMark
                    icon={agentAssignee.icon}
                    builtin={agentAssignee.builtin}
                    className="size-5"
                  />
                  <span data-testid="factory-ticket-agent-assignee" className="truncate">
                    {agentAssignee.name}
                  </span>
                </span>
              ) : (
                <TicketAssigneePicker
                  labels={ticket.labels}
                  identities={identities.data}
                  canEdit={canEdit}
                  write={assigneeWrite}
                  labelId={assigneeLabelId}
                  agentRequired={ticket.escalation != null}
                />
              )}
            </dd>
          </div>
          {handedTo && (
            <div className="flex min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
              <dt className="text-muted-foreground">Handed to</dt>
              <dd data-testid="factory-ticket-handed-to" className="min-w-0 break-words">
                {handedTo}
                {handOffProgress(listedHandOff) && (
                  <span className="text-muted-foreground"> · {handOffProgress(listedHandOff)}</span>
                )}
              </dd>
            </div>
          )}
          {taskProjectRef && (
            <TaskProjectRow projectId={taskProjectRef} boardId={projectId} ticketId={ticketId} />
          )}
          {ticket.escalation && escalationPerson && !isViewerOnTask(escalationPerson) && (
            <div className="flex min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
              <dt className="text-muted-foreground">Escalates to</dt>
              <dd
                data-testid="factory-ticket-escalation"
                data-lost-access={ticket.escalation.has_access ? undefined : ""}
                className="inline-flex min-w-0 items-center gap-1 break-words"
                title={escalationPerson}
              >
                <FactoryAvatar
                  name={personName(escalationPerson)}
                  colorKey={escalationPerson}
                  className={cn(
                    PHONE_AVATAR_CLASS,
                    !ticket.escalation.has_access && "opacity-50 grayscale",
                  )}
                />
                <span className="truncate">{personLabel(escalationPerson, viewerId)}</span>
                {!ticket.escalation.has_access && (
                  <span className="text-muted-foreground">(no longer has access)</span>
                )}
              </dd>
            </div>
          )}
          {targetDate && (
            <div className="flex min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
              <dt className="text-muted-foreground">Target date</dt>
              <dd data-testid="factory-ticket-target-date" title={targetDate}>
                {formatTargetDate(targetDate)}
              </dd>
            </div>
          )}
          {/* A Manager keeps the row: it's where they hand the task to someone else. */}
          {(!isViewerOnTask(ticket.owner_id) ||
            (canManageShares(permissionLevel ?? 0) && ownerHandoffsAvailable)) && (
            <div className="flex w-full min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
              <FactoryTicketOwner
                projectId={projectId}
                ticket={ticket}
                viewerId={viewerId}
                canManage={canManageShares(permissionLevel ?? 0) && ownerHandoffsAvailable}
                write={ownerWrite}
              />
            </div>
          )}
          {/* Where it came from is news even when it was the viewer who asked. */}
          {ticket.requested_by && (!isViewerOnTask(ticket.requested_by) || slack) && (
            <div className="flex min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
              <dt className="text-muted-foreground">Requested by</dt>
              <dd
                className="inline-flex min-w-0 items-center gap-1 break-words"
                title={ticket.requested_by}
              >
                <FactoryAvatar
                  name={personName(ticket.requested_by)}
                  colorKey={ticket.requested_by}
                  className={PHONE_AVATAR_CLASS}
                />
                <span className="truncate">{personLabel(ticket.requested_by, viewerId)}</span>
                {slack && (
                  <span className="shrink-0 text-muted-foreground">
                    via{" "}
                    {slack.threadUrl ? (
                      <a
                        href={slack.threadUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="underline underline-offset-2 hover:text-foreground"
                      >
                        Slack
                      </a>
                    ) : (
                      "Slack"
                    )}
                  </span>
                )}
              </dd>
            </div>
          )}
          <div className="flex min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
            <dt className="text-muted-foreground">Updated</dt>
            <dd>
              <SessionUpdatedLabel updatedAt={ticket.updated_at} />
            </dd>
          </div>
          <FactoryTaskCost projectId={projectId} ticketId={ticket.id} labels={ticket.labels} />
          {source && <TaskSourceDetail source={source} viewerId={viewerId} />}
          {/* Labels are the board's workings, so a task in its agent's chat only shows any it has. */}
          {(rowLabels.length > 0 || (canEdit && !agent)) && (
            <div className="flex w-full min-w-0 items-start gap-2 group-data-[columns=2]/ticket:contents">
              <dt className="sr-only self-start group-data-[columns=2]/ticket:not-sr-only group-data-[columns=2]/ticket:text-muted-foreground">
                Labels
              </dt>
              <dd data-testid="factory-ticket-labels" className="flex min-w-0 items-start gap-1">
                <TicketLabelChips
                  labels={rowLabels}
                  ask={ticket.ask}
                  viewerId={viewerId}
                  fullTextTooltips
                >
                  {canEdit && !agent && (
                    <TicketLabelEditor
                      labels={ticket.labels}
                      write={labelWrite}
                      agentRequired={ticket.escalation != null}
                    />
                  )}
                </TicketLabelChips>
              </dd>
            </div>
          )}
        </dl>
      </section>
      <div className="w-full empty:hidden" hidden={inChat}>
        {!inChat && (
          <FactoryTicketRoles
            projectId={projectId}
            ticketId={ticketId}
            labels={ticket.labels}
            ask={ticket.ask}
            viewerId={viewerId}
            returnFocusSessionId={returnFocusSessionId}
            onFocusReturned={onFocusReturned}
          />
        )}
      </div>
      <div className="w-full empty:hidden">
        <TaskSubtasks
          projectId={projectId}
          ticketId={ticketId}
          canEdit={canEdit}
          onOpen={openSubtask}
        />
      </div>
      <div className="w-full empty:hidden">
        <FactoryTicketPullRequests
          projectId={projectId}
          ticketId={ticketId}
          openedAt={opening.at}
          attachment={
            canEdit
              ? {
                  pending: attaching,
                  error:
                    attachmentResult?.variables?.sender.owner === factoryDraftSender().owner
                      ? attachmentResult.error
                      : undefined,
                  failedUrl: attachmentResult?.variables?.url,
                  submit: attachPullRequest,
                }
              : undefined
          }
        />
      </div>
      {/* A task's files sit with its pull requests, as what its agent made. */}
      {(twoColumns || agent) && (
        <div ref={placeAttachments} className="w-full has-[>div:empty]:hidden" />
      )}
      <div className="w-full empty:hidden">
        <FactoryRelatedTickets
          projectId={projectId}
          ticketId={ticketId}
          relatedIds={ticket.related_ids ?? NO_RELATED}
          stages={stages}
          onOpen={openSubtask}
        />
      </div>
    </>
  );
  const renderAsk = (pendingSignOffs?: ReactNode, hasSignableApproval = false) =>
    ticket.ask ? (
      <FactoryTicketDecision
        ask={ticket.ask}
        hasSignableApproval={hasSignableApproval}
        linkedPullRequests={linkedPullRequests}
        viewerId={viewerId}
        identities={identities.data}
        canAnswer={canEdit}
        answer={answer}
        onReply={() => {
          commentBox.current?.focus({ preventScroll: true });
        }}
        askText={fullAskText}
        afterQuestion={<BudgetAskSpend projectId={projectId} labels={ticket.labels} />}
        onShowAsk={(position) => {
          // The timeline seeks to, scrolls to and highlights the linked entry, and
          // scrolls again on each request, even when that entry was already linked.
          if (search.get("event") !== String(position))
            setSearch((current) => {
              const next = new URLSearchParams(current);
              next.set("event", String(position));
              return next;
            });
          setScrollRequest((current) => ({
            position,
            count: (current?.count ?? 0) + 1,
          }));
        }}
      >
        {pendingSignOffs}
      </FactoryTicketDecision>
    ) : null;
  // The board's own bookkeeping, such as "Updated the ticket", says nothing about the work. An
  // agent's chat never shows stages, so any move is bookkeeping there, even before stages load.
  const latestUpdate =
    ticket.latest_update &&
    !isBoardBookkeeping(ticket.latest_update, stage?.name) &&
    !(agent && ticket.latest_update.trim().startsWith("Moved to ")) &&
    plainBrief(
      briefForViewer(currentBriefWording(ticket.latest_update), viewerId, {
        address: ticket.ask != null,
      }),
      { cut: latestUpdateMayBeCut(ticket.latest_update) },
    );
  return (
    <FactoryTicketLayout
      title={ticket.title}
      titleContent={
        <div
          className="flex min-w-0 items-baseline gap-1.5 text-sm text-muted-foreground"
          title={`${barPrefix} · ${ticket.title}`}
        >
          <span className="min-w-0 max-w-[60%] shrink truncate tabular-nums">{barPrefix} · </span>
          <span className="min-w-0 flex-1 truncate font-medium text-foreground">
            {ticket.title}
          </span>
        </div>
      }
      heading={
        <div className="flex w-full min-w-0 flex-col gap-2">
          {/* In an agent's chat a task is named by its title alone. */}
          {!agent && (
            <FactoryTicketNumberCopy
              number={ticket.number}
              ticketId={ticketId}
              projectId={projectId}
            />
          )}
          <FactoryTicketTitle
            title={ticket.title}
            value={title}
            inputRef={editor.titleInputRef}
            triggerRef={editor.titleTriggerRef}
            canEdit={canEdit}
            editing={editor.editing.title}
            busy={editor.busy.title}
            error={titleError ? writeErrorMessage(titleError) : undefined}
            onChange={(value) => editor.change(ticket, "title", value)}
            onCommit={() => editor.commitTitle(ticket)}
            onStart={(field) => editor.start(ticket, field)}
            onCancel={() => editor.cancel("title")}
          />
          {titleAction}
          {agent && latestUpdate && (
            <p
              data-testid="factory-ticket-latest-update"
              className="line-clamp-2 text-sm wrap-anywhere text-muted-foreground"
              title={latestUpdate}
            >
              {latestUpdate}
            </p>
          )}
          <div className="flex w-full flex-col gap-2 empty:hidden">
            {ticket.ask?.reason === "question" && renderAsk()}
            {!ticket.ask && (
              <SubtaskAskDecision
                projectId={projectId}
                ticketId={ticketId}
                viewerId={viewerId}
                onOpen={openSubtask}
              />
            )}
            <FactoryTicketSignOffs
              key={`${projectId}:${ticketId}:${viewerId}`}
              projectId={projectId}
              ticket={ticket}
              viewerId={viewerId}
              active={!activityPaused}
              updating={ticketQuery.isFetching}
              approve={signOff}
              renderAsk={ticket.ask && ticket.ask.reason !== "question" ? renderAsk : undefined}
            />
          </div>
        </div>
      }
      properties={properties}
      scrollKey={
        activityPaused ? undefined : JSON.stringify(["factory-ticket", projectId, ticketId])
      }
      restoreScroll={parseEventPosition(search.get("event")) === null}
      actions={
        <>
          {cancelStage && (
            <FactoryTicketCancelButton
              projectId={projectId}
              ticketId={ticketId}
              cancelStageId={cancelStage.id}
              disabled={writePending}
            />
          )}
          <CopyTicketLinkButton ticketId={ticketId} projectId={projectId} number={ticket.number} />
        </>
      }
      footer={
        canEdit && (
          <TicketComment
            projectId={projectId}
            ticketId={ticketId}
            canEdit={canEdit}
            // An agent's roles are its internals, so its chat offers no role to mention.
            roles={agent ? NO_ROLES : (identities.data?.data ?? NO_ROLES)}
            commentBox={commentBox}
            placeholder={agent ? `Add a comment for ${agent.name}…` : undefined}
          />
        )
      }
      {...layout}
    >
      {(twoColumns) => (
        <div className="flex w-full min-w-0 flex-col gap-5">
          {createPortal(attachments, attachmentContainer)}
          <FactoryTicketDescription
            description={ticket.description}
            value={ticketMediaEditorText(description, projectId)}
            inputRef={editor.descriptionInputRef}
            triggerRef={editor.descriptionTriggerRef}
            sessionId={leadSessionId}
            projectId={projectId}
            renderMediaEditor={(input) => (
              <FactoryTicketMediaEditor
                projectId={projectId}
                text={description}
                updateText={updateDescriptionMedia}
                media={descriptionMedia}
                disabled={editor.busy.description}
              >
                {input}
              </FactoryTicketMediaEditor>
            )}
            canEdit={canEdit}
            editing={editor.editing.description}
            busy={editor.busy.description || descriptionMedia.pending}
            saving={editor.savingDescription}
            canSave={
              editor.isDirty(ticket, "description") &&
              !descriptionMedia.blocked &&
              description.length <= 3000
            }
            error={
              description.length > 3000
                ? "Shorten the description to 3000 characters before saving."
                : descriptionError
                  ? writeErrorMessage(descriptionError)
                  : undefined
            }
            onChange={(value) =>
              updateDescriptionMedia((current) => replaceTicketMediaText(current, value, projectId))
            }
            onStart={(field) => editor.start(ticket, field)}
            onSave={save}
            onCancel={() => {
              if (!descriptionMedia.pending) {
                descriptionMedia.discard();
                editor.cancel("description");
              }
            }}
          />
          {/* A hand-off's wait is on the agent its Handed to row names, and a task's State
              that already says Waiting on you needn't say it waits a second time. */}
          {!handOffWait && !(agent && shownState === "Waiting on you") && (
            <FactoryTicketWaitCard projectId={projectId} labels={ticket.labels} />
          )}
          {isEndStage(stages, stage) && (
            <FactoryTicketFinalResult
              projectId={projectId}
              ticket={ticket}
              fingerprint={stageSettingsFingerprint ?? null}
              active={!activityPaused}
              updating={ticketQuery.isFetching}
              fallbackSessionId={leadSessionId}
            />
          )}
          {changeStage.isError && !isSupersededWrite(changeStage.error) && (
            <WriteError error={changeStage.error} />
          )}
          {stateMove.isError && !isSupersededWrite(stateMove.error) && (
            <WriteError error={stateMove.error} />
          )}
          {!twoColumns && !agent && (
            <div ref={placeAttachments} className="w-full has-[>div:empty]:hidden" />
          )}
          <ActivityAgentActorContext.Provider value={agentActor}>
            <TicketActivity
              projectId={projectId}
              ticketId={ticketId}
              openedAt={opening.at}
              lastPosition={ticket.last_position}
              paused={activityPaused}
              viewerId={viewerId}
              fileSessionId={leadSessionId}
              scrollRequest={scrollRequest}
            />
          </ActivityAgentActorContext.Provider>
          {agent && canManageShares(permissionLevel ?? 0) && ticket.number && (
            <AgentTaskSessionsLink
              projectId={projectId}
              ticketId={ticketId}
              reference={`T-${ticket.number}`}
            />
          )}
        </div>
      )}
    </FactoryTicketLayout>
  );
}

/**
 * For an agent's Managers, a way to the raw sessions behind a task, for debugging; requesters
 * read its activity. Hidden until the task has one.
 */
function AgentTaskSessionsLink({
  projectId,
  ticketId,
  reference,
}: {
  projectId: string;
  ticketId: string;
  reference: string;
}) {
  // Shares its cache with the board's role cards, which page through the same list.
  const sessions = useInfiniteQuery({
    queryKey: [...factoryKeys.ticket(projectId, ticketId), "sessions"],
    queryFn: ({ pageParam }) => listTicketSessions(projectId, ticketId, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
  });
  if (!sessions.data?.pages[0]?.data.length) return null;
  return (
    <Link
      data-testid="factory-ticket-sessions-link"
      to={factoryTicketPath(projectId, reference)}
      className="self-start text-sm text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
    >
      Sessions <span className="text-xs">(Managers)</span>
    </Link>
  );
}

/** A ticket whose question a task's panel shows: a sub-task, or the one down its hand-off. */
type AskingTicket = Pick<Subtask, "project_id" | "ticket_id" | "number" | "title">;

/**
 * A sub-task's open question for the viewer, shown in its parent's panel while the parent
 * asks nothing itself, so it isn't left in a cut-off row preview where a Reply would answer
 * the parent. With several, the first in the task's order shows, as in the Tasks list. A
 * question asked down the task's hand-off, on another agent's board, comes after them.
 */
function SubtaskAskDecision({
  projectId,
  ticketId,
  viewerId,
  ...rest
}: {
  projectId: string;
  ticketId: string;
  viewerId: string | null;
  onOpen: (subtask: AskingTicket) => void;
}) {
  const client = useQueryClient();
  // The Sub-tasks section reads the same list, so this adds no request.
  const subtasks = useQuery({
    queryKey: taskSubtaskKeys.task(projectId, ticketId),
    queryFn: ({ signal }) => getTaskSubtasks(projectId, ticketId, signal),
  });
  // `needs_you` also covers sign-offs and asks the viewer may act on for others, so each
  // candidate's own ask decides, in order.
  const handOff = subtasks.data?.hand_off_ask;
  const candidates: { asking: AskingTicket; askedOn: string }[] = [
    ...(subtasks.data?.data ?? [])
      .filter((subtask) => subtask.needs_you && !subtask.hidden)
      .map((subtask) => ({
        asking: subtask,
        askedOn: `On sub-task ${subtask.number ? `T-${subtask.number} ` : ""}${subtask.title ?? ""}`,
      })),
    ...(handOff
      ? [
          {
            asking: handOff,
            askedOn: `On ${handOff.number ? `T-${handOff.number} in ` : ""}${handOff.project_name}: ${handOff.title}`,
          },
        ]
      : []),
  ];
  const tickets = useQueries({
    queries: candidates.map(({ asking }) =>
      factoryTicketQuery(client, asking.project_id, asking.ticket_id),
    ),
  });
  const index = tickets.findIndex(({ data }) => {
    const ask = data?.ask;
    return ask?.reason === "question" && askNeedsViewer(ask, viewerId);
  });
  const candidate = candidates[index];
  const ask = tickets[index]?.data?.ask;
  if (!candidate || !ask) return null;
  return (
    <SubtaskAsk
      key={`${candidate.asking.project_id}:${candidate.asking.ticket_id}`}
      subtask={candidate.asking}
      askedOn={candidate.askedOn}
      ask={ask}
      viewerId={viewerId}
      {...rest}
    />
  );
}

function SubtaskAsk({
  subtask,
  askedOn,
  ask,
  viewerId,
  onOpen,
}: {
  subtask: AskingTicket;
  askedOn: string;
  ask: TicketAsk;
  viewerId: string | null;
  onOpen: (subtask: AskingTicket) => void;
}) {
  const { project_id: subProjectId, ticket_id: subTicketId } = subtask;
  // Answering is a comment on the sub-task's board, which needs Editor there.
  const settings = useQuery({
    queryKey: factoryKeys.settings(subProjectId),
    queryFn: () => getFactorySettings(subProjectId),
  });
  const identities = useFactoryIdentities(subProjectId);
  const loadedEvents = useLoadedTicketEvents(subProjectId, subTicketId);
  const position = typeof ask.position === "number" ? ask.position : null;
  const loadedText = position !== null ? askCommentText(loadedEvents, position) : null;
  // An older ask at the old stored limit may be cut; its raising comment, just before the ask,
  // has the rest, and the sub-task's timeline isn't loaded here.
  const cut = storedQuestionMayBeCut(ask.question);
  const askComment = useQuery({
    queryKey: [...factoryKeys.ticket(subProjectId, subTicketId), "ask-comment", position],
    queryFn: () =>
      listTicketEvents(
        subProjectId,
        subTicketId,
        null,
        false,
        Math.max(0, (position ?? 0) - 2),
        (position ?? 0) + 1,
      ),
    enabled: cut && position !== null && loadedText === null,
  });
  const answer = useTicketWrite(subProjectId, subTicketId, (text: string) =>
    commentOnTicket(subProjectId, subTicketId, text),
  );
  // Until the access is known, its answer controls would flash the wrong way.
  if (!settings.data) return null;
  const open = () => onOpen(subtask);
  return (
    <FactoryTicketDecision
      ask={ask}
      viewerId={viewerId}
      identities={identities.data}
      canAnswer={canEditBoard(settings.data.permission_level ?? 0)}
      answer={answer}
      // A reply in the viewer's own words belongs on the sub-task, in its comment box.
      onReply={open}
      askText={
        loadedText ??
        (position !== null && askComment.data
          ? askCommentText(askComment.data.data, position)
          : null)
      }
      onShowAsk={open && (() => open())}
      askedOn={askedOn}
    />
  );
}

/** A write to the ticket that refreshes it and the board, with its refusal kept for display. */
function useTicketWrite<TVariables>(
  projectId: string,
  ticketId: string,
  write: (variables: TVariables) => Promise<unknown>,
  {
    onDone,
    mutationKey,
    keepFailures = false,
  }: {
    onDone?: (variables: TVariables) => void;
    mutationKey?: MutationKey;
    keepFailures?: boolean;
  } = {},
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationKey,
    ...(keepFailures ? { gcTime: Number.POSITIVE_INFINITY } : {}),
    mutationFn: write,
    onSuccess: (_result, variables) => {
      void queryClient.invalidateQueries({ queryKey: factoryKeys.ticket(projectId, ticketId) });
      void queryClient.invalidateQueries({ queryKey: factoryKeys.board(projectId) });
      // A task's detail reads its state from the Tasks list, so that refreshes too.
      void queryClient.invalidateQueries({ queryKey: globalTaskKeys.all });
      onDone?.(variables);
    },
  });
}

function WriteError({ error }: { error: unknown }) {
  return (
    <p role="alert" className="text-sm text-destructive">
      {writeErrorMessage(error)}
    </p>
  );
}

interface TicketEditFields {
  title: string;
  description: string;
}

/** One field's save: the title and the description each save on their own. */
interface TicketEditSubmission {
  sent: Partial<TicketEditFields>;
  sender: FactoryDraftSender;
  scope: string;
}

const EDIT_FIELDS = ["title", "description"] as const;
const NO_FIELDS: Record<TicketEditField, boolean> = { title: false, description: false };

function submittedField({ sent }: TicketEditSubmission): TicketEditField {
  return sent.title !== undefined ? "title" : "description";
}

function useTicketEditor(projectId: string, ticketId: string, active: boolean) {
  const owner = useWorkspaceDraftOwner();
  const scope = JSON.stringify([owner, projectId, ticketId]);
  const [localEdit, setLocalEdit] = useState<
    | (TicketEditFields & {
        scope: string;
        baseline: TicketEditFields;
        draftBacked: Record<TicketEditField, boolean>;
        open: Record<TicketEditField, boolean>;
      })
    | null
  >(null);
  const [draftTitle, setTitle] = useFactoryDraftValue(projectId, ticketId, "title");
  const [draftDescription, setDescription] = useFactoryDraftValue(
    projectId,
    ticketId,
    "description",
  );
  const drafted = { title: draftTitle, description: draftDescription };
  const local = localEdit?.scope === scope ? localEdit : null;
  // A stored draft keeps its field open; a field whose draft was cleared elsewhere closes.
  const isEditing = (field: TicketEditField) =>
    drafted[field] !== null || (local !== null && local.open[field] && !local.draftBacked[field]);
  const editingTitle = isEditing("title");
  const editingDescription = isEditing("description");
  // A closed field ignores a late commit, e.g. a blur fired as its input unmounts.
  const closed = useRef<Record<TicketEditField, boolean>>({ title: false, description: false });
  const setEditing = useCallback((next: boolean) => {
    if (next) return;
    closed.current = { title: true, description: true };
    setLocalEdit(null);
  }, []);
  function fields(ticket: Ticket): TicketEditFields {
    return {
      title:
        draftTitle ?? (local?.draftBacked.title ? ticket.title : (local?.title ?? ticket.title)),
      description:
        draftDescription ??
        (local?.draftBacked.description
          ? ticket.description
          : (local?.description ?? ticket.description)),
    };
  }
  function differs(field: TicketEditField, value: string, baseline: TicketEditFields) {
    return field === "title"
      ? value.trim() !== baseline.title.trim()
      : value !== baseline.description;
  }
  /** The value a save of `field` sends, or undefined when it hasn't changed. */
  function fieldChange(ticket: Ticket, field: TicketEditField): string | undefined {
    const current = fields(ticket)[field];
    const baseline = local?.baseline ?? ticket;
    const localOnly = local && !local.draftBacked[field] && differs(field, local[field], baseline);
    if ((drafted[field] !== null || localOnly) && differs(field, current, baseline))
      return field === "title" ? current.trim() : current;
    return undefined;
  }
  function closeField(field: TicketEditField, editScope = scope) {
    closed.current[field] = true;
    setLocalEdit((current) =>
      current?.scope === editScope
        ? {
            ...current,
            [field]: current.baseline[field],
            draftBacked: { ...current.draftBacked, [field]: false },
            open: { ...current.open, [field]: false },
          }
        : current,
    );
  }
  const titleInputRef = useRef<HTMLInputElement>(null);
  const descriptionInputRef = useRef<HTMLTextAreaElement>(null);
  const titleTriggerRef = useRef<HTMLButtonElement>(null);
  const descriptionTriggerRef = useRef<HTMLButtonElement>(null);
  const focusRequest = useRef<TicketEditField | null>(null);
  const wasEditing = useRef<Record<TicketEditField, string | null>>({
    title: null,
    description: null,
  });
  const queryClient = useQueryClient();
  const mutationKey = [...factoryKeys.ticket(projectId, ticketId), "edit"];
  const pendingFields = useMutationState({
    filters: { mutationKey, exact: true, status: "pending" },
    select: (mutation) => {
      const submission = mutation.state.variables as TicketEditSubmission | undefined;
      return submission ? submittedField(submission) : null;
    },
  });
  const savingTitle = pendingFields.includes("title");
  const savingDescription = pendingFields.includes("description");
  const statuses = useChangeStatusByItem<TicketEditSubmission>(
    mutationKey,
    ({ sender }) => sender.owner === owner,
    submittedField,
  );
  const failure = (field: TicketEditField) => {
    const status = statuses.get(field);
    return status?.kind === "failed" ? status : null;
  };
  function savePending(field: TicketEditField) {
    return queryClient
      .getMutationCache()
      .findAll({ mutationKey, exact: true, status: "pending" })
      .some((mutation) => {
        const submission = mutation.state.variables as TicketEditSubmission | undefined;
        return submission !== undefined && submittedField(submission) === field;
      });
  }
  const edit = useTicketWrite(
    projectId,
    ticketId,
    ({ sent }: TicketEditSubmission) => updateTicket(projectId, ticketId, sent),
    {
      mutationKey,
      keepFailures: true,
      onDone: (submission) => {
        const { sent, sender, scope: submittedScope } = submission;
        const field = submittedField(submission);
        const value = sent[field];
        if (value !== undefined)
          clearSentFactoryDrafts(projectId, ticketId, { [field]: value }, sender);
        const cache = queryClient.getMutationCache();
        // This save is still pending here, so it becomes the one bounded success kept for its
        // field until this owner lands another edit of it. Other pending attempts remain.
        for (const mutation of cache.findAll({ mutationKey, exact: true })) {
          const earlier = mutation.state.variables as TicketEditSubmission | undefined;
          if (
            mutation.state.status !== "pending" &&
            earlier?.sender.owner === sender.owner &&
            submittedField(earlier) === field
          )
            cache.remove(mutation);
        }
        closeField(field, submittedScope);
      },
    },
  );
  const changeStage = useTicketWrite(projectId, ticketId, (stageId: string) =>
    updateTicket(projectId, ticketId, { stage_id: stageId }),
  );
  const saving = pendingFields.length > 0;
  const writePending = saving || changeStage.isPending;
  const busy = {
    title: savingTitle || changeStage.isPending,
    description: savingDescription || changeStage.isPending,
  };
  useLayoutEffect(() => {
    const request = focusRequest.current;
    focusRequest.current = null;
    if (request && isEditing(request) && active) {
      const input = request === "title" ? titleInputRef.current : descriptionInputRef.current;
      if (canReturnFocusTo(input)) input.focus();
    }
  });
  useEffect(() => {
    const fieldStates = {
      title: { open: editingTitle, saving: savingTitle, trigger: titleTriggerRef },
      description: {
        open: editingDescription,
        saving: savingDescription,
        trigger: descriptionTriggerRef,
      },
    };
    for (const field of EDIT_FIELDS) {
      const { open, saving: fieldSaving, trigger } = fieldStates[field];
      if (open) {
        // A field a stored draft reopens takes commits again, as one the pencil opens does.
        if (wasEditing.current[field] !== scope) closed.current[field] = false;
        wasEditing.current[field] = scope;
      } else if (wasEditing.current[field] === scope && !fieldSaving) {
        const element = trigger.current;
        if (active && document.activeElement === document.body && canReturnFocusTo(element))
          element.focus();
        wasEditing.current[field] = null;
      }
    }
  }, [active, editingTitle, editingDescription, savingTitle, savingDescription, scope]);
  function cancel(field: TicketEditField) {
    if (busy[field]) return;
    (field === "title" ? setTitle : setDescription)(null);
    closeField(field);
    failure(field)?.dismiss();
  }
  function save(ticket: Ticket, field: TicketEditField) {
    const value = fieldChange(ticket, field);
    if (
      value === undefined ||
      (field === "title" && !value) ||
      changeStage.isPending ||
      savePending(field)
    )
      return;
    edit.mutate({ sent: { [field]: value }, sender: factoryDraftSender(), scope });
  }
  return {
    titleInputRef,
    descriptionInputRef,
    titleTriggerRef,
    descriptionTriggerRef,
    editing: { title: editingTitle, description: editingDescription },
    busy,
    setEditing,
    fields,
    setTitle,
    setDescription,
    changeStage,
    writePending,
    savingDescription,
    error: (field: TicketEditField) => (isEditing(field) ? (failure(field)?.error ?? null) : null),
    start: (ticket: Ticket, field: TicketEditField) => {
      if (busy[field]) return;
      closed.current[field] = false;
      if (!isEditing(field)) {
        setLocalEdit((current) => {
          const base =
            current?.scope === scope
              ? current
              : {
                  scope,
                  title: ticket.title,
                  description: ticket.description,
                  baseline: { title: ticket.title, description: ticket.description },
                  draftBacked: NO_FIELDS,
                  open: NO_FIELDS,
                };
          return {
            ...base,
            [field]: ticket[field],
            baseline: { ...base.baseline, [field]: ticket[field] },
            draftBacked: { ...base.draftBacked, [field]: false },
            open: { ...base.open, [field]: true },
          };
        });
      }
      edit.reset();
      failure(field)?.dismiss();
      focusRequest.current = field;
    },
    isDirty: (ticket: Ticket, field: TicketEditField) => fieldChange(ticket, field) !== undefined,
    change: (
      ticket: Ticket,
      field: TicketEditField,
      update: string | ((current: string) => string),
    ) => {
      closed.current[field] = false;
      const baseline = local?.baseline ?? { title: ticket.title, description: ticket.description };
      (field === "title" ? setTitle : setDescription)((current) => {
        const value =
          typeof update === "function" ? update(current ?? fields(ticket)[field]) : update;
        const next = { ...fields(ticket), [field]: value };
        const changed = differs(field, value, baseline);
        const draftBacked = {
          title: (local?.draftBacked.title ?? false) || draftTitle !== null,
          description: (local?.draftBacked.description ?? false) || draftDescription !== null,
        };
        draftBacked[field] = changed;
        const open = { ...(local?.open ?? NO_FIELDS), [field]: true };
        setLocalEdit({ scope, ...next, baseline, draftBacked, open });
        return changed ? value : null;
      });
    },
    cancel,
    save,
    /** Enter, ✓ or leaving the field: saves a changed title, else just closes the editor. */
    commitTitle: (ticket: Ticket) => {
      if (busy.title || closed.current.title) return;
      if (fieldChange(ticket, "title")) save(ticket, "title");
      else cancel("title");
    },
  };
}

function TicketActivity({
  projectId,
  ticketId,
  openedAt,
  lastPosition,
  paused,
  viewerId,
  fileSessionId,
  scrollRequest,
}: {
  projectId: string;
  ticketId: string;
  openedAt: number;
  lastPosition: number;
  paused: boolean;
  viewerId: string | null;
  fileSessionId: string | null;
  scrollRequest: { position: number; count: number } | null;
}) {
  const firstUnreadPosition = useInitialUnreadPosition(projectId, ticketId, viewerId, paused);
  return paused ? null : (
    <FactoryTicketActivity
      projectId={projectId}
      ticketId={ticketId}
      openedAt={openedAt}
      lastPosition={lastPosition}
      firstUnreadPosition={firstUnreadPosition}
      viewerId={viewerId}
      fileSessionId={fileSessionId}
      scrollRequest={scrollRequest}
    />
  );
}

function TicketComment({
  projectId,
  ticketId,
  canEdit,
  roles,
  commentBox,
  placeholder = "Add a comment; @ mentions a role",
}: {
  projectId: string;
  ticketId: string;
  canEdit: boolean;
  roles: readonly ProjectIdentity[];
  commentBox: RefObject<HTMLTextAreaElement | null>;
  placeholder?: string;
}) {
  const [text, setText] = useFactoryDraft(projectId, ticketId, "comment");
  const isMobile = useIsMobileViewport();
  const media = useFactoryTicketMedia(projectId, ticketId, "comment", setText);
  // On a phone the box rests as one line, so the ticket keeps the screen. Once tapped it stays
  // open until the comment posts: a tap on an action can blur it before the tap lands.
  const [opened, setOpened] = useState(false);
  const form = useRef<HTMLFormElement>(null);
  const resting = isMobile && !opened && !text.trim() && media.entries.length === 0 && !media.error;
  const queryClient = useQueryClient();
  // One per ticket, so a post still pending when the panel reopens, or sign-in settles, isn't
  // made twice.
  const mutationKey = [...factoryKeys.ticket(projectId, ticketId), "comment"];
  const posting = useIsMutating({ mutationKey }) > 0;
  const comment = useMutation({
    mutationKey,
    mutationFn: ({ sent }: { sent: string; sender: FactoryDraftSender }) =>
      commentOnTicket(projectId, ticketId, sent.trim()),
    onSuccess: async ({ ticket }, { sent, sender }) => {
      const queryKey = factoryKeys.ticket(projectId, ticketId);
      // The response has the detail GET's fields; an older in-flight read must not replace it.
      await queryClient.cancelQueries({ queryKey, exact: true });
      const applied = queryClient.setQueryData<Ticket>(queryKey, (current) =>
        !current || current.last_position > ticket.last_position ? current : ticket,
      );
      // Activity may still be ahead even after a catch-up read exhausted its retries.
      const activityAhead =
        applied !== undefined &&
        queryClient
          .getQueriesData<ActivityData>({ queryKey: [...queryKey, "events"] })
          .some(([, data]) =>
            getTrustedTicketActivityEvents(data).some(
              (event) => event.position > applied.last_position,
            ),
          );
      if (applied === undefined || activityAhead)
        void queryClient.invalidateQueries({ queryKey, exact: true });
      // A comment can also settle labels, so read all new events to preserve contiguous history.
      void queryClient.invalidateQueries({ queryKey: [...queryKey, "events"] });
      // Board pages add viewer-specific status and filter membership absent from the response.
      void queryClient.invalidateQueries({ queryKey: factoryKeys.board(projectId) });
      clearSentFactoryDrafts(projectId, ticketId, { comment: sent }, sender);
      // Still in the box, someone may write another, so it rests only once they've left.
      if (!form.current?.contains(document.activeElement)) setOpened(false);
    },
  });
  function post(event: FormEvent) {
    event.preventDefault();
    // Keyboard submits can arrive while the button is disabled.
    if (
      canEdit &&
      text.trim() &&
      text.length <= 2000 &&
      !media.isBlocked() &&
      queryClient.isMutating({ mutationKey }) === 0
    ) {
      comment.mutate({ sent: text, sender: factoryDraftSender() });
    }
  }
  function commentKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.defaultPrevented || isImeCompositionKeyEvent(event)) return;
    if (isComposerAltNewlineKey(event)) {
      event.preventDefault();
      const input = event.currentTarget;
      const retainedLength = input.value.length - (input.selectionEnd - input.selectionStart);
      if (input.maxLength < 0 || retainedLength < input.maxLength) insertComposerText(input, "\n");
    } else if (isComposerSendKey(event, readSubmitWithModEnter(), isMobile)) {
      event.preventDefault();
      if (!event.repeat) event.currentTarget.form?.requestSubmit();
    }
  }
  return (
    <form
      ref={form}
      onSubmit={post}
      onFocus={() => setOpened(true)}
      data-resting={resting || undefined}
      className="flex min-w-0 flex-col gap-2 rounded-xl border p-2 focus-within:border-ring focus-within:ring-2 focus-within:ring-ring/50"
    >
      <FactoryTicketMediaEditor
        projectId={projectId}
        text={text}
        updateText={setText}
        media={media}
        disabled={posting}
        mediaClassName="max-h-[min(12rem,25dvh)] overflow-y-auto overscroll-contain"
        toolbarHidden={resting}
        toolbarStart={
          <ProjectLinkCreate projectId={projectId} ticketId={ticketId} compact disabled={posting} />
        }
        toolbarEnd={
          <Button
            type="submit"
            size="sm"
            className="mobile-touch-target"
            disabled={!text.trim() || posting || media.blocked || text.length > 2000}
          >
            {posting ? "Posting…" : "Comment"}
          </Button>
        }
      >
        <RoleMentionTextarea
          ref={commentBox}
          aria-label="Comment"
          placeholder={placeholder}
          value={ticketMediaEditorText(text, projectId)}
          maxLength={2000}
          rows={resting ? 1 : 3}
          className={cn(
            "max-h-[min(10rem,20dvh)] resize-none border-0 bg-transparent shadow-none focus-visible:ring-0 dark:bg-transparent",
            resting && "min-h-9",
          )}
          placement="top"
          roles={roles}
          onValueChange={(value) =>
            setText((current) => replaceTicketMediaText(current, value, projectId))
          }
          onKeyDown={commentKeyDown}
        />
      </FactoryTicketMediaEditor>
      {text.length > 2000 && (
        <p role="alert" className="text-sm text-destructive">
          Shorten the comment to 2000 characters before posting.
        </p>
      )}
      {comment.isError && <WriteError error={comment.error} />}
    </form>
  );
}

/** A task's label names its project by id; the row shows the project's name, linking to it. */
function TaskProjectRow({
  projectId,
  boardId,
  ticketId,
}: {
  projectId: string;
  boardId: string;
  ticketId: string;
}) {
  const project = useQuery({
    queryKey: projectByIdKey(projectId),
    queryFn: ({ signal }) => getProject(projectId, signal),
    // custom-lint: disable-next=web-transient-retry -- fails fast so the view falls back at once
    retry: false,
  });
  // A project the viewer can't open has no name to show, and its id says nothing. As on the
  // Tasks list, the project must name this task back, so a label pointed elsewhere links nowhere.
  const linked = (project.data?.config as Record<string, unknown> | undefined)?.omni_task as
    { board?: unknown; ticket_id?: unknown } | undefined;
  if (!project.data || linked?.board !== boardId || linked?.ticket_id !== ticketId) return null;
  return (
    <div className="flex min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
      <dt className="text-muted-foreground">Project</dt>
      <dd className="min-w-0 break-words">
        <Link
          data-testid="factory-ticket-task-project"
          to={projectHomePath(project.data.name, project.data.id)}
          className="text-sm text-muted-foreground underline-offset-4 hover:text-foreground hover:underline"
        >
          {project.data.name}
        </Link>
      </dd>
    </div>
  );
}

/** How far the agent a task was handed to has got with it, as the detail's Handed to row says. */
function handOffProgress(handOff: TaskHandOff | null | undefined): string | null {
  if (!handOff) return null;
  if (handOff.their_task) return `filed as its ${handOff.their_task}`;
  // An answer naming no task of its own says nothing a person can follow up on.
  if (handOff.acknowledged) return null;
  if (handOff.started === true) return "started";
  if (handOff.started === false) return "not started yet";
  return null;
}
