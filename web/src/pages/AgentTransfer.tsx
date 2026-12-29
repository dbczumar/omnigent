// Transferring an agent to another person, on its Settings page. The owner offers
// it; it keeps running as them until the recipient sets its identity, which makes
// the recipient its owner. Service principal recipients aren't supported yet.

import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { RadioGroupSegment, RadioGroupSegmented } from "@/components/ui/radio-group";
import {
  cancelOmniAgentTransfer,
  setOmniAgentIdentity,
  transferOmniAgent,
  type OmniAgent,
} from "@/lib/omniAgentsApi";
import { personName } from "@/projectHome/factoryTicketLabels";

function whenText(epochSeconds: number | null | undefined): string {
  if (!epochSeconds) return "";
  return new Date(epochSeconds * 1000).toLocaleDateString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

function Person({ userId, viewerId }: { userId: string | null; viewerId: string | null }) {
  if (userId === null) return <>someone</>;
  if (userId === viewerId) return <>you</>;
  return <span title={userId}>{personName(userId)}</span>;
}

/** Whether the viewer has anything to see or do about the agent's transfer. */
export function showsAgentTransfer(
  agent: OmniAgent,
  isOwner: boolean,
  viewerId: string | null,
): boolean {
  const pending = agent.transfer ?? null;
  return (
    isOwner ||
    (pending !== null && viewerId !== null && pending.to === viewerId) ||
    (agent.transfers?.length ?? 0) > 0
  );
}

/**
 * The agent's transfer state and the action the viewer can take on it: the owner
 * transfers or cancels, the recipient sets the identity. Renders nothing for others
 * unless the agent has changed hands before.
 */
export function AgentTransfer({
  agent,
  isOwner,
  viewerId,
  onChanged,
}: {
  agent: OmniAgent;
  isOwner: boolean;
  viewerId: string | null;
  onChanged: (updated: OmniAgent) => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pending = agent.transfer ?? null;
  const last = agent.transfers?.at(-1) ?? null;
  const isRecipient = pending !== null && viewerId !== null && pending.to === viewerId;

  const run = async (action: () => Promise<OmniAgent>) => {
    setBusy(true);
    setError(null);
    try {
      await onChanged(await action());
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const history = last && (
    <span className="block text-sm text-muted-foreground" data-testid="agent-transfer-history">
      Transferred from <Person userId={last.from} viewerId={viewerId} /> to{" "}
      <Person userId={last.to} viewerId={viewerId} /> by{" "}
      <Person userId={last.by} viewerId={viewerId} /> on {whenText(last.identity_set_at)}.
    </span>
  );

  if (!isOwner && !isRecipient) {
    return history ? <div data-testid="agent-transfer">{history}</div> : null;
  }

  return (
    <div className="flex flex-col gap-1.5" data-testid="agent-transfer">
      {pending === null ? (
        <>
          <span className="text-sm text-muted-foreground">
            Give this agent to someone else. It keeps running as you until they set its identity.
          </span>
          <div>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setOpen(true)}
              className="max-md:h-11"
              data-testid="agent-transfer-open"
            >
              Transfer…
            </Button>
          </div>
        </>
      ) : isRecipient ? (
        <>
          <span className="text-sm" data-testid="agent-transfer-pending">
            <Person userId={pending.by ?? agent.owner} viewerId={viewerId} /> is transferring this
            agent to you. Set its identity to take it over: new work then runs as you, and tickets
            already running finish as before.
          </span>
          <div>
            <Button
              size="sm"
              disabled={busy}
              onClick={() => void run(() => setOmniAgentIdentity(agent.id))}
              className="max-md:h-11"
              data-testid="agent-transfer-accept"
            >
              Run as me
            </Button>
          </div>
        </>
      ) : (
        <>
          <span className="text-sm" data-testid="agent-transfer-pending">
            Waiting for <Person userId={pending.to} viewerId={viewerId} /> to set its identity.
            Until then it runs as you.
          </span>
          <div>
            <Button
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => void run(() => cancelOmniAgentTransfer(agent.id))}
              className="max-md:h-11"
              data-testid="agent-transfer-cancel"
            >
              Cancel transfer
            </Button>
          </div>
        </>
      )}
      {error && (
        <span className="text-sm text-destructive" role="alert">
          {error}
        </span>
      )}
      {history}
      <TransferDialog
        open={open}
        agentName={agent.name}
        onOpenChange={setOpen}
        onTransfer={async (to) => {
          const updated = await transferOmniAgent(agent.id, to);
          await onChanged(updated);
        }}
      />
    </div>
  );
}

function TransferDialog({
  open,
  agentName,
  onOpenChange,
  onTransfer,
}: {
  open: boolean;
  agentName: string;
  onOpenChange: (open: boolean) => void;
  onTransfer: (to: string) => Promise<void>;
}) {
  const [to, setTo] = useState("");
  // The recipient awaiting an explicit second click; a transfer is hard to undo.
  const [confirming, setConfirming] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const changeOpen = (next: boolean) => {
    if (!next) {
      // Stay open while the transfer is in flight, so its outcome is seen.
      if (saving) return;
      setConfirming(null);
      setError(null);
    }
    onOpenChange(next);
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    setConfirming(to.trim());
  };

  const confirm = async (recipient: string) => {
    setSaving(true);
    setError(null);
    try {
      await onTransfer(recipient);
      setTo("");
      setConfirming(null);
      onOpenChange(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  if (confirming !== null) {
    return (
      <Dialog open={open} onOpenChange={changeOpen}>
        <DialogContent>
          <div className="flex flex-col gap-3" data-testid="agent-transfer-confirm-step">
            <DialogHeader>
              <DialogTitle>Transfer {agentName}?</DialogTitle>
              <DialogDescription>
                <span
                  className="font-medium text-foreground"
                  data-testid="agent-transfer-recipient"
                >
                  {confirming}
                </span>{" "}
                becomes its owner once they accept, and you become an Editor. Until they accept, it
                keeps running as you.
              </DialogDescription>
            </DialogHeader>
            {error && (
              <span className="text-sm text-destructive" role="alert">
                {error}
              </span>
            )}
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={saving}
                onClick={() => setConfirming(null)}
                data-testid="agent-transfer-confirm-cancel"
              >
                Cancel
              </Button>
              <Button
                type="button"
                disabled={saving}
                onClick={() => void confirm(confirming)}
                data-testid="agent-transfer-confirm"
              >
                Transfer to {personName(confirming)}
              </Button>
            </DialogFooter>
          </div>
        </DialogContent>
      </Dialog>
    );
  }

  return (
    <Dialog open={open} onOpenChange={changeOpen}>
      <DialogContent>
        <form onSubmit={(event) => void submit(event)} className="flex flex-col gap-3">
          <DialogHeader>
            <DialogTitle>Transfer agent</DialogTitle>
            <DialogDescription>
              The new owner sets its identity. Until they do, it keeps running as you. Its Managers,
              Editors, threads, mandate, memory and skills stay; you become an Editor.
            </DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-1.5">
            <span id="agent-transfer-to-kind" className="text-sm font-medium">
              Transfer to
            </span>
            <RadioGroupSegmented aria-labelledby="agent-transfer-to-kind" value="person">
              <RadioGroupSegment value="person" data-testid="agent-transfer-to-person">
                A person
              </RadioGroupSegment>
              <RadioGroupSegment
                value="service_principal"
                disabled
                data-testid="agent-transfer-to-service-principal"
              >
                A service principal
              </RadioGroupSegment>
            </RadioGroupSegmented>
            <span className="text-sm text-muted-foreground">
              Service principal owners are coming.
            </span>
          </div>
          <Input
            aria-label="New owner"
            placeholder="Their email"
            value={to}
            maxLength={128}
            onChange={(event) => setTo(event.target.value)}
            autoFocus
            data-testid="agent-transfer-to"
          />
          {error && (
            <span className="text-sm text-destructive" role="alert">
              {error}
            </span>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => changeOpen(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={to.trim() === ""} data-testid="agent-transfer-submit">
              Continue
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
