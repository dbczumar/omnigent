import { useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { BotIcon, ChevronRightIcon, PlusIcon } from "lucide-react";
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
import { Textarea } from "@/components/ui/textarea";
import { useNavigate } from "@/lib/routing";
import { cn } from "@/lib/utils";
import {
  OMNI_AGENTS_QUERY_KEY,
  createOmniAgent,
  getOmniAgentThread,
  listOmniAgents,
  type OmniAgent,
} from "@/lib/omniAgentsApi";
import starfishIcon from "@/assets/omnigent-starfish-icon.png";
import { SIDEBAR_HOVER_HIGHLIGHT, SIDEBAR_ROW } from "./sidebarStyles";

/** Where a click on an agent goes: its thread, or a new chat in its project. */
export function agentDestination(agent: OmniAgent, conversationId: string | null): string {
  return conversationId
    ? `/c/${encodeURIComponent(conversationId)}`
    : `/?project=${encodeURIComponent(agent.name)}`;
}

function AgentIcon({ agent }: { agent: OmniAgent }) {
  return agent.icon === "starfish" ? (
    <img src={starfishIcon} alt="" className="size-4 shrink-0" />
  ) : (
    <BotIcon className="ui-icon text-muted-foreground" />
  );
}

/** Omni first, then the viewer's agents; a click opens the viewer's one thread. */
export function AgentsSection() {
  const navigate = useNavigate();
  const [collapsed, setCollapsed] = useState(false);
  const [creating, setCreating] = useState(false);
  const { data: agents = [] } = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    staleTime: 30_000,
  });

  const open = async (agent: OmniAgent) => {
    let conversationId: string | null = null;
    try {
      conversationId = (await getOmniAgentThread(agent.id)).conversation_id;
    } catch {
      // No thread to show; a new chat in the agent's project starts one.
    }
    navigate(agentDestination(agent, conversationId));
  };

  return (
    <section data-testid="sidebar-agents">
      <div className="group/header relative flex items-center">
        <button
          type="button"
          aria-expanded={!collapsed}
          onClick={() => setCollapsed((c) => !c)}
          className="group flex h-7 w-full items-center gap-1 border-0 pr-0 pl-2 text-left text-sm font-normal text-muted-foreground transition-colors hover:text-foreground max-md:pl-4"
        >
          <span className="min-w-0 truncate">Agents</span>
          <ChevronRightIcon
            className={cn(
              "size-3.5 shrink-0 transition-[transform,opacity] md:opacity-0 md:group-hover:opacity-100",
              !collapsed && "rotate-90",
            )}
          />
        </button>
        <Button
          variant="ghost"
          size="icon"
          aria-label="New agent"
          title="New agent"
          data-testid="sidebar-agents-new"
          className="absolute top-1/2 right-1 size-6 -translate-y-1/2"
          onClick={() => setCreating(true)}
        >
          <PlusIcon className="ui-icon" />
        </Button>
      </div>
      {!collapsed && (
        <ul className="flex flex-col">
          {agents.map((agent) => (
            <li key={agent.id}>
              <button
                type="button"
                data-testid={`sidebar-agent-${agent.builtin ?? agent.id}`}
                title={agent.description || agent.name}
                onClick={() => void open(agent)}
                className={cn(
                  SIDEBAR_ROW,
                  SIDEBAR_HOVER_HIGHLIGHT,
                  "flex w-full items-center border-0 text-left text-foreground transition-colors",
                )}
              >
                <AgentIcon agent={agent} />
                <span className="min-w-0 truncate">{agent.name}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <NewAgentDialog
        open={creating}
        onOpenChange={setCreating}
        onCreated={(agent) => navigate(agentDestination(agent, null))}
      />
    </section>
  );
}

function NewAgentDialog({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: (agent: OmniAgent) => void;
}) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [instructions, setInstructions] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const agent = await createOmniAgent({
        name: name.trim(),
        description: description.trim(),
        instructions: instructions.trim(),
      });
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY }),
        // The composer resolves `?project=` from the projects list.
        queryClient.invalidateQueries({ queryKey: ["projects"] }),
      ]);
      setName("");
      setDescription("");
      setInstructions("");
      onOpenChange(false);
      onCreated(agent);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <form onSubmit={(event) => void submit(event)} className="flex flex-col gap-3">
          <DialogHeader>
            <DialogTitle>New agent</DialogTitle>
            <DialogDescription>
              An agent keeps one ongoing thread with you and works from its instructions.
            </DialogDescription>
          </DialogHeader>
          <Input
            aria-label="Name"
            placeholder="Name"
            value={name}
            maxLength={120}
            onChange={(event) => setName(event.target.value)}
            autoFocus
          />
          <Input
            aria-label="Description"
            placeholder="What it's for (optional)"
            value={description}
            maxLength={500}
            onChange={(event) => setDescription(event.target.value)}
          />
          <Textarea
            aria-label="Instructions"
            placeholder="Instructions (optional)"
            value={instructions}
            rows={5}
            onChange={(event) => setInstructions(event.target.value)}
          />
          {error && <p className="text-sm text-destructive">{error}</p>}
          <DialogFooter>
            <Button type="button" variant="ghost" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={saving || name.trim() === ""}>
              Create
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
