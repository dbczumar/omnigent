// Confirmation for deleting an agent. Deleting archives the agent with its
// sessions, automations, memory and the private agents it made, and it can be
// restored for a while, so the copy names what goes and says it comes back.

import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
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
  OMNI_AGENTS_QUERY_KEY,
  deleteOmniAgent,
  getOmniAgentDeletion,
  type OmniAgent,
  type OmniAgentDeletion,
} from "@/lib/omniAgentsApi";

function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

/** "3 sessions, 1 automation, its memory and Hotfixes", for the confirmation. */
export function deletionSummary(preview: OmniAgentDeletion): string {
  const parts = [
    plural(preview.sessions, "session", "sessions"),
    plural(preview.automations, "automation", "automations"),
    "its memory",
  ];
  if (preview.agents.length === 1) parts.push(`the agent it made, ${preview.agents[0].name}`);
  else if (preview.agents.length > 1)
    parts.push(
      `${preview.agents.length} agents it made (${preview.agents.map((a) => a.name).join(", ")})`,
    );
  return `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`;
}

/** Days a deleted agent stays restorable; the server keeps it for 30. */
export const RESTORE_WINDOW_DAYS = 30;

export function DeleteAgentDialog({
  agent,
  open,
  onOpenChange,
  onDeleted,
}: {
  agent: OmniAgent;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDeleted?: () => void;
}) {
  const queryClient = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const preview = useQuery({
    queryKey: [...OMNI_AGENTS_QUERY_KEY, agent.id, "deletion"],
    queryFn: () => getOmniAgentDeletion(agent.id),
    enabled: open,
    staleTime: 0,
  });

  useEffect(() => {
    if (open) setError(null);
  }, [open]);

  const confirm = async () => {
    setDeleting(true);
    setError(null);
    try {
      await deleteOmniAgent(agent.id);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY }),
        queryClient.invalidateQueries({ queryKey: ["projects"] }),
        queryClient.invalidateQueries({ queryKey: ["conversations"] }),
      ]);
      onOpenChange(false);
      onDeleted?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setDeleting(false);
    }
  };

  const loadError = preview.error instanceof Error ? preview.error.message : null;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent data-testid="delete-agent-dialog">
        <DialogHeader>
          <DialogTitle>Delete {agent.name}?</DialogTitle>
          <DialogDescription data-testid="delete-agent-summary">
            {preview.data ? (
              <>
                This archives <span className="text-foreground">{agent.name}</span> with{" "}
                <span className="text-foreground">{deletionSummary(preview.data)}</span>. Its
                automations stop running. You can restore it from Recently deleted for{" "}
                {RESTORE_WINDOW_DAYS} days.
              </>
            ) : (
              "Checking what this agent owns…"
            )}
          </DialogDescription>
        </DialogHeader>
        {(error ?? loadError) && <p className="text-sm text-destructive">{error ?? loadError}</p>}
        <DialogFooter>
          <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            type="button"
            variant="destructive"
            data-testid="delete-agent-confirm"
            disabled={deleting || !preview.data}
            onClick={() => void confirm()}
          >
            Delete agent
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
