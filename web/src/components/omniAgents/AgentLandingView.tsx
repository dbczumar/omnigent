// Agent-branded landing view for an existing persistent Omni Agent before its
// primary thread has a first message (`/?agent=<id>&project=<name>`).
// Renders the agent's own avatar, name, and composer instead of the generic
// project folder landing view, with zero edits to ChatPage or NewChatDialog.

import { ArrowUpIcon, Loader2Icon } from "lucide-react";
import { type FormEvent, useCallback, useState } from "react";

import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { useSessionStart } from "@/components/sessionStart/SessionStartFields";
import { Button } from "@/components/ui/button";
import { claimOmniAgentThread, getOmniAgentThread, type OmniAgent } from "@/lib/omniAgentsApi";
import { useNavigate } from "@/lib/routing";

const AGENT_SESSION_SCOPE = "omni-agent";

export interface AgentLandingViewProps {
  agentId: string;
  agent: OmniAgent | null;
  fallbackName: string;
}

export function AgentLandingView({ agentId, agent, fallbackName }: AgentLandingViewProps) {
  const navigate = useNavigate();
  const sessionStart = useSessionStart(AGENT_SESSION_SCOPE);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const agentName = agent?.name ?? fallbackName;
  const sessionStartLoading =
    !sessionStart.ready &&
    (sessionStart.hosts === undefined ||
      sessionStart.agents === undefined ||
      (sessionStart.hostOnline && sessionStart.workspacePath === null));
  const interactionDisabled = sending || sessionStartLoading;

  const handleSend = useCallback(
    async (promptText: string) => {
      const trimmed = promptText.trim();
      if (!trimmed || interactionDisabled) return;
      setSending(true);
      setError(null);
      try {
        try {
          const existing = await getOmniAgentThread(agentId);
          if (existing.conversation_id) {
            navigate(`/c/${encodeURIComponent(existing.conversation_id)}`);
            return;
          }
        } catch {
          // Proceed to start a new thread if lookup fails.
        }
        if (!sessionStart.ready) {
          setError(`No host is ready to message ${agentName} right now. Please try again.`);
          return;
        }
        const { session } = await sessionStart.create({
          projectId: agent?.project_id ?? agentId,
          title: agentName,
          text: trimmed,
          sendsTextOnOpen: true,
        });
        let targetConversationId = session.id;
        try {
          const claimed = await claimOmniAgentThread(agentId, session.id);
          if (claimed.conversation_id) targetConversationId = claimed.conversation_id;
        } catch {
          // The session already lives in the agent's project and will be adopted on reselect.
        }
        navigate(`/c/${encodeURIComponent(targetConversationId)}`);
      } catch {
        setError(`Could not start a conversation with ${agentName} right now. Please try again.`);
      } finally {
        setSending(false);
      }
    },
    [agent?.project_id, agentId, agentName, interactionDisabled, navigate, sessionStart],
  );

  const handleSubmit = useCallback(
    (event: FormEvent) => {
      event.preventDefault();
      void handleSend(draft);
    },
    [draft, handleSend],
  );

  const subtitle =
    agent?.description?.trim() ||
    `Message ${agentName} to set goals, check progress, or delegate work.`;

  return (
    <div
      className="flex min-h-0 flex-1 flex-col items-center justify-start overflow-y-auto px-4 pb-6 pt-20 md:justify-center md:pb-8 md:pt-14"
      data-testid="agent-landing-view"
      data-agent-id={agentId}
    >
      <div className="flex w-full max-w-2xl flex-col items-center gap-4 md:gap-6">
        <div className="flex flex-col items-center gap-2 text-center">
          <div
            data-testid="agent-landing-avatar"
            className="flex size-12 items-center justify-center rounded-2xl bg-muted/60"
          >
            <AgentAvatar
              icon={agent?.icon ?? null}
              builtin={agent?.builtin ?? null}
              size={32}
              className="size-8"
            />
          </div>
          <h1 className="text-2xl font-semibold tracking-tight text-foreground">{agentName}</h1>
          <p className="max-w-md text-sm text-muted-foreground">{subtitle}</p>
        </div>

        <form
          onSubmit={handleSubmit}
          className="flex w-full items-end gap-2 rounded-xl border border-border bg-card p-2 shadow-sm"
          aria-label={`Message ${agentName}`}
        >
          <textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void handleSend(draft);
              }
            }}
            placeholder={`Message ${agentName}…`}
            aria-label={`Message ${agentName}`}
            rows={2}
            disabled={sending}
            data-testid="agent-landing-prompt-input"
            className="min-h-[44px] flex-1 resize-none bg-transparent px-2 py-2 text-sm text-foreground placeholder:text-muted-foreground focus:outline-none"
          />
          <Button
            type="submit"
            size="icon"
            disabled={interactionDisabled || draft.trim().length === 0}
            aria-label={`Send message to ${agentName}`}
            data-testid="agent-landing-submit"
            className="mobile-touch-target min-h-[44px] min-w-[44px] shrink-0"
          >
            {interactionDisabled ? (
              <Loader2Icon aria-hidden="true" className="size-4 animate-spin" />
            ) : (
              <ArrowUpIcon aria-hidden="true" className="size-4" />
            )}
          </Button>
        </form>

        {error ? (
          <p role="alert" className="text-sm text-destructive" data-testid="agent-landing-error">
            {error}
          </p>
        ) : null}
      </div>
    </div>
  );
}
