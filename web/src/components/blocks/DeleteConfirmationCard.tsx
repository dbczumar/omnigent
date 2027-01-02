// Inline card for a deletion the agent asked the person to confirm (`sys_goal_delete`).
// The tool returned at once and deleted nothing; Delete or Keep it here (or in Needs you)
// settles it. Waiting status comes from the one shared pending list, so any number of cards
// cost one poll; a confirmation missing from that list is fetched once by id to show its
// outcome, so a reload or the other surface's answer shows it instead of live buttons.
import { useQuery } from "@tanstack/react-query";
import { Trash2Icon } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  useDecideDeleteConfirmation,
  usePendingDeleteConfirmations,
} from "@/hooks/useDeleteConfirmations";
import { ApiError } from "@/lib/apiError";
import {
  deleteConfirmationQueryKey,
  getDeleteConfirmation,
  type DeleteConfirmationStatus,
  type DeleteConfirmationTarget,
} from "@/lib/deleteConfirmationsApi";
import { cn } from "@/lib/utils";
import { asRecord } from "./SkillSaveCard";
import { TOOL_SURFACE_WIDTH_CLASS } from "./toolSurface";

export const DELETE_CONFIRMATION_CARD_TYPE = "omni_delete_confirmation";

const DELETE_CONFIRMATION_TOOL_LEAVES = new Set(["sys_goal_delete"]);

export interface DeleteConfirmationFence {
  confirmationId: string;
  target: DeleteConfirmationTarget;
  name?: string;
}

/** Whether a tool call name (with or without MCP prefix) can emit a confirmation card. */
export function isDeleteConfirmationToolName(name: string): boolean {
  const leaf = name.split("__").pop() ?? name;
  return DELETE_CONFIRMATION_TOOL_LEAVES.has(leaf);
}

/** The confirmation a delete tool's result points at, from its typed `card` field. */
export function parseDeleteConfirmationCard(output: unknown): DeleteConfirmationFence | null {
  const out = asRecord(output);
  if (!out || typeof out.error === "string") return null;
  const card = asRecord(out.card);
  if (!card || card.type !== DELETE_CONFIRMATION_CARD_TYPE) return null;
  const confirmationId = typeof card.confirmation === "string" ? card.confirmation.trim() : "";
  if (!confirmationId || (card.target !== "goal" && card.target !== "skill")) return null;
  const fence: DeleteConfirmationFence = { confirmationId, target: card.target };
  if (typeof card.name === "string" && card.name.trim()) fence.name = card.name.trim();
  return fence;
}

const TARGET_LABEL: Record<DeleteConfirmationTarget, string> = { goal: "goal", skill: "skill" };

const DONE_HEADING: Record<Exclude<DeleteConfirmationStatus, "pending">, string> = {
  deleted: "Deleted",
  kept: "Kept",
  withdrawn: "No longer waiting",
};

/** Phone buttons meet the 44px touch floor; the desktop keeps the compact size. */
const TOUCH_TARGET_CLASS = "min-h-[44px] sm:min-h-0";

export function DeleteConfirmationCard({ fence }: { fence: DeleteConfirmationFence }) {
  const { confirmationId } = fence;
  const pendingList = usePendingDeleteConfirmations();
  const waitingItem = pendingList.data?.find((item) => item.id === confirmationId);
  // Once the shared list has answered without it, the confirmation is settled (or never
  // listed); read its outcome a single time. No per-card polling.
  const settledLookup = useQuery({
    queryKey: deleteConfirmationQueryKey(confirmationId),
    queryFn: () => getDeleteConfirmation(confirmationId),
    enabled: !waitingItem && (pendingList.isSuccess || pendingList.isError),
    staleTime: (query) => (query.state.data?.status === "pending" ? 0 : Infinity),
    refetchInterval: false,
  });
  const decide = useDecideDeleteConfirmation();

  const data =
    decide.data?.id === confirmationId ? decide.data : (waitingItem ?? settledLookup.data);
  const name = data?.name ?? fence.name ?? "";
  const label = TARGET_LABEL[data?.target ?? fence.target];
  const status = data?.status;
  const gone =
    settledLookup.isError || (decide.error instanceof ApiError && decide.error.status === 404);
  const heading =
    status && status !== "pending"
      ? `${DONE_HEADING[status]}: ${label}`
      : gone
        ? DONE_HEADING.withdrawn
        : `Delete this ${label}?`;
  const waiting = status === "pending" && !gone;

  return (
    <section
      aria-label="Delete confirmation"
      data-testid="delete-confirmation-card"
      className={cn(
        "not-prose my-1 flex flex-col gap-1.5 rounded-md border border-border bg-muted/30 px-3 py-2 text-sm",
        TOOL_SURFACE_WIDTH_CLASS,
      )}
    >
      <div className="flex items-start gap-1.5">
        <Trash2Icon className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" aria-hidden />
        <span className="min-w-0 font-medium" role={waiting ? undefined : "status"}>
          {heading}
        </span>
      </div>
      {name && <p className="m-0 min-w-0 pl-5 break-words">{name}</p>}
      {waiting && (
        <>
          <p className="m-0 pl-5 text-xs text-muted-foreground">
            Nothing is deleted until you choose. You can also answer it in Needs you.
          </p>
          <div className="flex flex-wrap gap-2 pl-5">
            <Button
              size="sm"
              variant="destructive"
              className={TOUCH_TARGET_CLASS}
              disabled={decide.isPending}
              onClick={() => decide.mutate({ id: confirmationId, decision: "approve" })}
            >
              Delete
            </Button>
            <Button
              size="sm"
              variant="outline"
              className={TOUCH_TARGET_CLASS}
              disabled={decide.isPending}
              onClick={() => decide.mutate({ id: confirmationId, decision: "deny" })}
            >
              Keep it
            </Button>
          </div>
        </>
      )}
      {decide.isError && !gone && (
        <p className="m-0 pl-5 text-destructive" role="alert">
          {decide.error instanceof ApiError && decide.error.status === 403
            ? decide.error.message
            : "Couldn't answer it. Try again."}
        </p>
      )}
    </section>
  );
}
