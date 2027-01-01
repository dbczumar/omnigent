// Zero-form landing for creating a persistent Omni Agent (`/?new-agent=1`).
// Uses the existing AgentGreeting + starter cards and a single message input
// — no setup form, no modal, and no edits to ChatPage or NewChatDialog.

import { useQueryClient } from "@tanstack/react-query";
import { ArrowUpIcon, Loader2Icon } from "lucide-react";
import { type FormEvent, useCallback, useRef, useState } from "react";

import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { useSessionStart } from "@/components/sessionStart/SessionStartFields";
import { Button } from "@/components/ui/button";
import {
  claimOmniAgentThread,
  createOmniAgent,
  getOmniAgentThread,
  OMNI_AGENTS_QUERY_KEY,
} from "@/lib/omniAgentsApi";
import { useNavigate } from "@/lib/routing";
import { AgentGreeting } from "@/shell/agentLanding/AgentLanding";
import { type AgentStarter, OMNI_STARTERS } from "@/shell/agentLanding/agentStarters";

const NEW_AGENT_SESSION_SCOPE = "omni-new-agent";

export function NewAgentLandingView() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const sessionStart = useSessionStart(NEW_AGENT_SESSION_SCOPE);
  const [draft, setDraft] = useState("");
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const createdAgentRef = useRef<{ id: string; name: string } | null>(null);

  const sessionStartLoading =
    !sessionStart.ready &&
    Boolean(
      sessionStart.hosts?.isPending ||
      sessionStart.agents?.isPending ||
      (sessionStart.hostOnline && sessionStart.workspacePath === null),
    );
  const interactionDisabled = creating || sessionStartLoading;

  const handleStart = useCallback(
    async (promptText: string) => {
      const trimmed = promptText.trim();
      if (!trimmed || interactionDisabled) return;
      setCreating(true);
      setError(null);
      try {
        let created = createdAgentRef.current;
        if (created === null) {
          created = await createOmniAgent({ instructions: trimmed });
          createdAgentRef.current = created;
          await queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY });
        }
        if (sessionStart.ready) {
          const { session } = await sessionStart.create({
            projectId: created.id,
            title: created.name,
            text: trimmed,
            sendsTextOnOpen: true,
          });
          let targetConversationId = session.id;
          try {
            const claimed = await claimOmniAgentThread(created.id, session.id);
            if (claimed.conversation_id) targetConversationId = claimed.conversation_id;
          } catch {
            // The session already lives in the agent's project and will be adopted on reselect.
          }
          createdAgentRef.current = null;
          navigate(`/c/${encodeURIComponent(targetConversationId)}`);
          return;
        }
        try {
          const thread = await getOmniAgentThread(created.id);
          if (thread.conversation_id) {
            createdAgentRef.current = null;
            navigate(`/c/${encodeURIComponent(thread.conversation_id)}`);
            return;
          }
        } catch {
          // Fall through to the agent landing URL when no host/sandbox is ready yet.
        }
        createdAgentRef.current = null;
        navigate(
          `/?agent=${encodeURIComponent(created.id)}&project=${encodeURIComponent(created.name)}`,
        );
      } catch {
        setError("Could not start the new agent right now. Please try again.");
      } finally {
        setCreating(false);
      }
    },
    [interactionDisabled, navigate, queryClient, sessionStart],
  );

  const handleStarter = useCallback(
    (starter: AgentStarter) => {
      void handleStart(starter.prompt);
    },
    [handleStart],
  );

  const handleSubmit = useCallback(
    (event: FormEvent) => {
      event.preventDefault();
      void handleStart(draft);
    },
    [draft, handleStart],
  );

  return (
    <div
      className="flex min-h-0 flex-1 flex-col items-center justify-start overflow-y-auto px-4 pb-6 pt-20 md:justify-center md:pb-8 md:pt-14"
      data-testid="new-agent-landing"
    >
      <div className="flex w-full max-w-2xl flex-col items-center gap-4 md:gap-6">
        <AgentGreeting
          icon={<AgentAvatar icon={null} builtin="omni" size={40} className="size-10" />}
          agentName="your new agent"
          heading="New agent"
          intro="Describe the role or ongoing work you want this agent to own, or start with one of these."
          starters={OMNI_STARTERS}
          disabled={interactionDisabled}
          onSend={handleStarter}
        />

        <form
          onSubmit={handleSubmit}
          className="flex w-full items-end gap-2 rounded-xl border border-border bg-card p-2 shadow-sm"
          aria-label="Start a new persistent agent"
        >
          <textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void handleStart(draft);
              }
            }}
            placeholder="What should this agent own?"
            aria-label="What should this agent own?"
            rows={2}
            disabled={creating}
            data-testid="new-agent-prompt-input"
            className="min-h-[44px] flex-1 resize-none bg-transparent px-2 py-2 text-sm text-foreground placeholder:text-muted-foreground focus:outline-none"
          />
          <Button
            type="submit"
            size="icon"
            disabled={interactionDisabled || draft.trim().length === 0}
            aria-label="Create agent"
            data-testid="new-agent-submit"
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
          <p role="alert" className="text-sm text-destructive" data-testid="new-agent-error">
            {error}
          </p>
        ) : null}
      </div>
    </div>
  );
}
