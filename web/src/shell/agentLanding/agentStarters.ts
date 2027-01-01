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
      "Every 15 minutes, look through your connected sources for anything waiting on you and add it to your Tasks. Small things get handled for you.",
    prompt:
      'Every 15 minutes, look through my connected sources for anything that needs me and add each item to my Tasks list. Handle the quick ones yourself. Set this up as an automation named "Find work from connected sources", then run it once now.',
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

/** Ends in sentence punctuation, allowing a closing quote or bracket after it. */
const CLOSED_SENTENCE = /[.!?…]["'”’)]*$/;

/**
 * Who the agent is, from its name and description. A lowercase noun phrase with no
 * closing punctuation, like Omni's "your chief of staff", reads as part of the name's
 * sentence. Anything else, usually a sentence typed in Agent settings (even a lowercase
 * one like "writes release notes"), stands as its own.
 */
function agentIntroduction(name: string, description: string | null | undefined): string {
  // A typo'd ending ("x..", "x .") would otherwise show as typed; an ellipsis stays.
  const text = description
    ?.trim()
    .replace(/\s+([.!?])$/, "$1")
    .replace(/(^|[^.])\.\.$/, "$1.");
  if (!text) return `I'm ${name}.`;
  if (/^(your|my|our|a|an|the)\s/.test(text) && !CLOSED_SENTENCE.test(text)) {
    return `I'm ${name}, ${text}.`;
  }
  const sentence = text[0].toUpperCase() + text.slice(1);
  return `I'm ${name}. ${sentence}${CLOSED_SENTENCE.test(text) ? "" : "."}`;
}

/** The line under an agent's greeting. */
export function agentIntro(
  agent: { name: string; description?: string | null },
  hasStarters: boolean,
): string {
  const who = agentIntroduction(agent.name, agent.description);
  return `${who} Ask for anything, big or small${hasStarters ? ", or start with one of these." : "."}`;
}
