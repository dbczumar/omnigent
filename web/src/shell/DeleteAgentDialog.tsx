// Confirmation for deleting an agent for good, worded like deleting a session.
// Archiving is the undoable way to set an agent aside, so this one has no Undo.

import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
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
  DELETED_OMNI_AGENTS_QUERY_KEY,
  OMNI_AGENTS_QUERY_KEY,
  purgeOmniAgent,
  type OmniAgent,
} from "@/lib/omniAgentsApi";

export function DeleteAgentDialog({
  agent,
  open,
  onOpenChange,
  onDeleted,
  overlayProps,
}: {
  agent: OmniAgent;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDeleted?: () => void;
  /** At a Settings site, the props tying the dialog to the row that opened it. */
  overlayProps?: Record<string, string>;
}) {
  const queryClient = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

  useEffect(() => {
    if (open) setError(null);
  }, [open]);

  const confirm = async () => {
    setDeleting(true);
    setError(null);
    try {
      await purgeOmniAgent(agent.id);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY }),
        queryClient.invalidateQueries({ queryKey: DELETED_OMNI_AGENTS_QUERY_KEY }),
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

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent {...overlayProps} data-testid="delete-agent-dialog">
        <DialogHeader>
          <DialogTitle>Delete agent?</DialogTitle>
          <DialogDescription data-testid="delete-agent-summary">
            <span className="font-medium break-all">{agent.name}</span> and its sessions,
            automations, memory and the private agents it made will be removed. This cannot be
            undone.
          </DialogDescription>
        </DialogHeader>
        {error && <p className="text-sm text-destructive">{error}</p>}
        <DialogFooter>
          <Button
            data-settings-row-action="cancel"
            type="button"
            variant="ghost"
            disabled={deleting}
            onClick={() => onOpenChange(false)}
          >
            Cancel
          </Button>
          <Button
            data-settings-row-action="delete"
            type="button"
            variant="destructive"
            data-testid="delete-agent-confirm"
            disabled={deleting}
            onClick={() => void confirm()}
          >
            Delete
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
