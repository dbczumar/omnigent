import type { LucideIcon } from "lucide-react";
import { CodeXmlIcon, GitPullRequestIcon, MessageSquareTextIcon, RadarIcon } from "lucide-react";

/** A card under an agent's greeting; clicking it sends `prompt` as the person's message. */
export interface AgentStarter {
  title: string;
  description: string;
  prompt: string;
  icon: LucideIcon;
  featured?: boolean;
}

/**
 * Omni's starters. None names a particular source: Omni reads whatever is
 * connected on its host, so the same card works for everyone.
 */
export const OMNI_STARTERS: readonly AgentStarter[] = [
  {
    title: "Find work for me",
    description:
      "Each weekday morning, look through your connected sources for anything waiting on you and add it to your Tasks. Small things get handled for you.",
    prompt:
      "Every weekday at 9am, look through my connected sources for anything that needs me and add each item to my Tasks list. Handle the quick ones yourself. Set this up as an automation, then run it once now.",
    icon: RadarIcon,
    featured: true,
  },
  {
    title: "Catch me up",
    description: "What happened since yesterday that I should know about?",
    prompt:
      "Catch me up: what happened in my connected sources since yesterday that I should know about or act on?",
    icon: MessageSquareTextIcon,
  },
  {
    title: "Land my open PRs",
    description: "Get CI green, address review comments and follow up with reviewers.",
    prompt:
      "Help me land my open pull requests: fix failing CI, address review comments, and follow up with reviewers who haven't responded.",
    icon: GitPullRequestIcon,
  },
  {
    title: "Build a feature",
    description: "Plan it, build it in small tested slices, and open PRs for my review.",
    prompt:
      "Help me build a feature. Ask me what it is, plan it, build it in small slices with tests, and open pull requests for my review.",
    icon: CodeXmlIcon,
  },
];

/** The starters an agent offers in an empty thread; only the built-in Omni has any so far. */
export function agentStarters(builtin: string | null | undefined): readonly AgentStarter[] {
  return builtin === "omni" ? OMNI_STARTERS : [];
}

/** A description as its own sentence: capitalized and ending in one stop, whatever was typed. */
function asSentence(text: string): string {
  const trimmed = text.trim().replace(/\.+$/, "").trimEnd();
  if (!trimmed) return "";
  const sentence = trimmed[0].toUpperCase() + trimmed.slice(1);
  return /[.!?…]$/.test(sentence) ? sentence : `${sentence}.`;
}

/** The line under an agent's greeting. */
export function agentIntro(
  agent: { name: string; description?: string | null },
  hasStarters: boolean,
): string {
  const description = asSentence(agent.description ?? "");
  const who = description ? `I'm ${agent.name}. ${description}` : `I'm ${agent.name}.`;
  return `${who} Ask for anything, big or small${hasStarters ? ", or start with one of these." : "."}`;
}
