// A task row's ⋯ menu: the state moves the viewer can make, with the same rules as the task's
// State picker. A list reads its boards' stages ahead, so the menu opens with its moves.
import { useIsMutating, useQueries, useQuery } from "@tanstack/react-query";
import { MoreHorizontalIcon } from "lucide-react";
import { useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { PopoverAnchor } from "@/components/ui/popover";
import { canEditBoard, factoryKeys, getFactorySettings, writeErrorMessage } from "@/lib/factoryApi";
import type { GlobalTask } from "@/lib/globalTasksApi";
import { cn } from "@/lib/utils";
import { FactoryTicketCancel } from "@/projectHome/FactoryTicketCancel";
import {
  TaskStateMoveLabel,
  type TicketStateMove,
  type TicketStateMoveKind,
  ticketStateMoves,
  ticketStateMutationKey,
  useTicketStateMove,
} from "@/projectHome/ticketStateMoves";

const MENU_NAMES: Record<TicketStateMoveKind, string> = {
  done: "Mark done",
  cancel: "Cancel task…",
  reopen: "Reopen",
};

const TOAST_TEXT: Record<TicketStateMoveKind, string> = {
  done: "Marked done",
  // The cancel confirm toasts its own text; this entry keeps the lookup total.
  cancel: "Task canceled",
  reopen: "Reopened",
};

function settingsQuery(projectId: string) {
  return {
    queryKey: factoryKeys.settings(projectId),
    queryFn: () => getFactorySettings(projectId),
  };
}

/** Stages change rarely, so a list's rows share one read of a board's for this long. */
const BOARD_STAGES_FRESH_MS = 5 * 60_000;

/**
 * Reads the stages of every board a list's rows (sub-tasks' included) are on, so a row's menu
 * opens with its moves instead of loading them on the tap. The list observes each read, so it
 * stays cached for as long as the list shows and is read again only once it's stale.
 */
export function usePrefetchTaskRowMoves(tasks: readonly GlobalTask[]) {
  const projectIds = new Set<string>();
  for (const task of tasks) {
    projectIds.add(task.project_id);
    for (const subTask of task.sub_tasks ?? []) projectIds.add(subTask.project_id);
  }
  useQueries({
    queries: [...projectIds].sort().map((projectId) => ({
      ...settingsQuery(projectId),
      staleTime: BOARD_STAGES_FRESH_MS,
      // Only the cache matters here; the list doesn't re-render for these reads.
      notifyOnChangeProps: [] as const,
    })),
  });
}

/**
 * The ⋯ beside a task row. Hidden until hover on a wide list, as the Spaces list's row menu is,
 * and always shown in the narrow layout, at the end of the row's second line. Clicks in it never
 * reach the row, which opens the task.
 */
export function TaskRowMenu({
  task,
  viewerId,
  className,
}: {
  task: GlobalTask;
  viewerId: string | null;
  className?: string;
}) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [cancelOpen, setCancelOpen] = useState(false);
  const [cancelStageId, setCancelStageId] = useState<string | null>(null);
  // The menu hands focus to the cancel confirm, rather than back to its trigger.
  const handOffFocus = useRef(false);

  function startCancel(stageId: string) {
    handOffFocus.current = true;
    setCancelStageId(stageId);
    setCancelOpen(true);
  }

  return (
    <span
      className={cn("flex size-6 items-center justify-center", className)}
      onClick={(event) => event.stopPropagation()}
      onKeyDown={(event) => event.stopPropagation()}
    >
      <FactoryTicketCancel
        projectId={task.project_id}
        ticketId={task.id}
        cancelStageId={cancelStageId}
        open={cancelOpen}
        onOpenChange={setCancelOpen}
      >
        <PopoverAnchor asChild>
          <span className="flex">
            <DropdownMenu open={menuOpen} onOpenChange={setMenuOpen}>
              <DropdownMenuTrigger asChild>
                <Button
                  id={`task-row-menu-${task.id}`}
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  aria-label={`Actions for ${task.title}`}
                  className={cn(
                    // A 44px touch target on a phone, drawn at its usual size.
                    "mobile-hit-area text-muted-foreground transition-opacity",
                    // Hidden until the row is hovered or focused on a wide list; always shown in
                    // the narrow layout, where there's no hover.
                    "@min-[641px]:opacity-0 @min-[641px]:group-hover/task-row:opacity-100 @min-[641px]:group-has-[:focus-visible]/task-row:opacity-100 @min-[641px]:aria-expanded:opacity-100",
                  )}
                >
                  <MoreHorizontalIcon className="size-4" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent
                align="end"
                className="min-w-40"
                onCloseAutoFocus={(event) => {
                  if (handOffFocus.current) {
                    handOffFocus.current = false;
                    event.preventDefault();
                  }
                }}
              >
                <TaskRowMoves task={task} viewerId={viewerId} onCancel={startCancel} />
              </DropdownMenuContent>
            </DropdownMenu>
          </span>
        </PopoverAnchor>
      </FactoryTicketCancel>
    </span>
  );
}

/** The menu's items, which mount only while it's open. */
function TaskRowMoves({
  task,
  viewerId,
  onCancel,
}: {
  task: GlobalTask;
  viewerId: string | null;
  onCancel: (stageId: string) => void;
}) {
  const settings = useQuery({
    ...settingsQuery(task.project_id),
    staleTime: BOARD_STAGES_FRESH_MS,
  });
  const stateMove = useTicketStateMove(task.project_id, task.id);
  // The row's stage only catches up after the write, so the moves wait for it.
  const writing =
    useIsMutating({ mutationKey: ticketStateMutationKey(task.project_id, task.id) }) > 0;
  const stageId = task.stage?.id ?? "";
  const moves = settings.data
    ? ticketStateMoves(
        { stageId, requestedBy: task.requested_by },
        settings.data.stages.stages,
        viewerId,
        canEditBoard(settings.data.permission_level ?? 0),
      )
    : [];

  function choose(move: TicketStateMove) {
    if (move.kind === "cancel") {
      onCancel(move.stageId);
      return;
    }
    // Undo goes back to the stage the row was in, whatever group the row is in by then.
    const previousStageId = stageId;
    // Async, so the toast still lands if the task has moved to another group by the time it does.
    stateMove.mutateAsync({ stageId: move.stageId }).then(
      () =>
        toast(
          TOAST_TEXT[move.kind],
          previousStageId
            ? {
                action: {
                  label: "Undo",
                  onClick: () =>
                    void stateMove
                      .mutateAsync({ stageId: previousStageId })
                      .catch((error: unknown) => toast.error(writeErrorMessage(error))),
                },
              }
            : undefined,
        ),
      (error: unknown) => toast.error(writeErrorMessage(error)),
    );
  }

  if (writing) return <DropdownMenuItem disabled>Saving…</DropdownMenuItem>;
  // Stages already read still give the moves, even if a later read failed. A read that failed
  // ahead of the tap is tried again here, so it shows as loading till then.
  if (!settings.data) {
    if (settings.isError && !settings.isFetching)
      return <DropdownMenuItem disabled>Couldn’t load moves</DropdownMenuItem>;
    return <DropdownMenuItem disabled>Loading…</DropdownMenuItem>;
  }
  if (moves.length === 0) return <DropdownMenuItem disabled>No moves for you</DropdownMenuItem>;
  return (
    <>
      {moves.map((move) => (
        <DropdownMenuItem key={move.kind} onSelect={() => choose(move)}>
          <TaskStateMoveLabel kind={move.kind} name={MENU_NAMES[move.kind]} />
        </DropdownMenuItem>
      ))}
    </>
  );
}
