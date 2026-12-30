// A session's tasks for the Tasks tab and the chat's task preview: its plan's
// steps when it has a plan, otherwise the agent's own task list.

import { useChildSessions } from "@/hooks/useChildSessions";
import { useConversationEntryValue } from "@/hooks/useConversationEntryState";
import { useSessionJournal, type SessionJournalView } from "@/hooks/useSessionJournal";
import { useSessionWorking } from "@/hooks/useSessionWorking";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { isFeatureEnabled } from "@/lib/capabilities";
import { hasPendingOwnElicitation } from "@/lib/blocks";
import { parentIdFromLabels } from "@/lib/sessionHost";
import { messagedSinceLastTaskMarker } from "@/lib/taskActivity";
import {
  newTurnStillStarting,
  turnEndedWithReply,
  turnReplyStillSettling,
} from "@/lib/turnStopReason";
import {
  isPlanComplete,
  pausedLabel,
  planGraphRevision,
  sessionTaskList,
  WORKFLOW_QUESTION_PHASE,
  type JournalEntry,
  type PausedLabel,
  type SessionTaskList,
} from "@/lib/sessionJournal";

const NO_ENTRIES: JournalEntry[] = [];

export interface SessionTasksView extends SessionTaskList {
  /** The session's journal; empty on servers that keep none. */
  journal: SessionJournalView;
  /** Whether the server keeps session journals. */
  journalSupported: boolean;
  /** True until it's known whether the session has a plan. */
  loading: boolean;
  /**
   * Whether the session's work is in flight, so a started task is running: its
   * turn, a background task (such as a shell the agent left running between
   * turns) or a sub-agent it started.
   */
  sessionWorking: boolean;
  /**
   * What the list says while the session is idle with tasks the agent could
   * run and none waiting for the user: "Waiting on you" while a question is
   * open, "Run ended" after an automation run, null after the agent's reply
   * (the next step is the person's), else "Stopped". Null otherwise.
   */
  paused: PausedLabel | null;
  /**
   * Whether the person can ask the agent to continue the plan: it's idle with
   * tasks it could run, whatever the reason it stopped or is waiting. Unlike
   * `paused`, a reply leaves it true, since the next step is still runnable.
   */
  continuable: boolean;
  /**
   * Whether the list had finished before the person's latest message: it was an
   * earlier job's, so the chat's preview leaves it out. The Plan tab still shows it.
   */
  finishedEarlier: boolean;
}

/**
 * @param conversationId - The session; undefined while it has none.
 * @param enabled - Whether to load the journal now, e.g. while the tab shows.
 */
export function useSessionTasks(
  conversationId: string | undefined,
  enabled: boolean,
): SessionTasksView {
  const serverInfo = useServerInfo();
  const workflowsEnabled = isFeatureEnabled(serverInfo, "workflows");
  const journalSupported =
    workflowsEnabled && serverInfo !== "loading" && serverInfo.session_journal === true;
  const journal = useSessionJournal(conversationId, enabled && journalSupported);
  const nativeTasks = useConversationEntryValue(conversationId ?? null, (state) => state.todos);
  // The same list the Agents rail reads. A side chat isn't delegated work.
  const { children } = useChildSessions(conversationId ?? null);
  const workersRunning = children.some(
    (child) => child.busy && parentIdFromLabels(child.labels) === null,
  );
  const sessionWorking = useSessionWorking(conversationId ?? null) || workersRunning;
  // A question or permission prompt in the chat waiting for the user's answer. A
  // workflow question marks only its own task, which the journal already shows.
  const awaitingUser = useConversationEntryValue(conversationId ?? null, (state) =>
    hasPendingOwnElicitation(
      state.blocks.filter(
        (block) => block.type === "elicitation" && block.phase !== WORKFLOW_QUESTION_PHASE,
      ),
      conversationId ?? null,
    ),
  );
  const endedWithReply = useConversationEntryValue(conversationId ?? null, (state) =>
    turnEndedWithReply(state.blocks),
  );
  // A question the agent asked and the person hasn't answered, including a workflow
  // question whose journal status arrives after the turn ends. Until then the turn
  // reads as stopped, so the question must count as the reason it's waiting. A
  // question the person skipped is resolved, so it doesn't hold the pill.
  const questionPending = useConversationEntryValue(conversationId ?? null, (state) =>
    hasPendingOwnElicitation(state.blocks, conversationId ?? null),
  );
  // A reply still streaming as a live preview at the idle edge, or a newer message
  // whose turn hasn't started: either way the turn isn't stopped yet.
  const replySettling = useConversationEntryValue(
    conversationId ?? null,
    (state) =>
      turnReplyStillSettling(state.blocks, state) || newTurnStillStarting(state.blocks, state),
  );
  const messagedSinceMarker = useConversationEntryValue(conversationId ?? null, (state) =>
    messagedSinceLastTaskMarker(state.blocks),
  );
  const entries = journalSupported ? journal.entries : NO_ENTRIES;
  const tasks = sessionTaskList(
    entries,
    journal.error ? [] : nativeTasks,
    sessionWorking,
    awaitingUser,
  );
  return {
    ...tasks,
    journal,
    journalSupported,
    loading: serverInfo === "loading" || journal.isLoading,
    sessionWorking,
    continuable: !replySettling && pausedLabel(tasks.progress, entries, sessionWorking) !== null,
    paused: replySettling
      ? null
      : pausedLabel(
          tasks.progress,
          entries,
          sessionWorking,
          undefined,
          questionPending ? "question" : endedWithReply ? "reply" : null,
        ),
    finishedEarlier:
      messagedSinceMarker &&
      (isPlanComplete(tasks.progress, planGraphRevision(entries)) ||
        // A list that ended with failures finished too: "Finished, 1 failed".
        (tasks.progress.length > 0 &&
          tasks.progress.every((item) => item.state === "done" || item.state === "failed"))),
  };
}
