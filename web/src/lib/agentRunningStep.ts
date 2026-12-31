import type { AnyBlock } from "@/lib/blocks";
import { splitToolName } from "@/lib/toolTitle";

type StepLine = (args: Record<string, unknown>) => string;

function named(base: string, args: Record<string, unknown>): string {
  const name = typeof args.name === "string" ? args.name.trim() : "";
  return name ? `${base}: ${name}` : base;
}

/**
 * What an agent's chat says it's doing while a step runs, in the person's words. A chat
 * folds its work away, so without this a long setup reads as a bare "Working…". Only
 * steps listed here are named; any other tool keeps "Working…", so no tool name or id
 * reaches the person.
 */
const STEP_LINES: Record<string, StepLine> = {
  omni_agent_introduce: () => "Picking my name and look",
  omni_agent_describe: () => "Saving what I'm for",
  omni_mandate_edit: () => "Taking on the job",
  sys_scheduled_task_list: () => "Checking your automations",
  sys_scheduled_task_create: (args) => named("Setting up an automation", args),
  sys_scheduled_task_update: (args) => named("Updating an automation", args),
  sys_scheduled_task_run: () => "Running a first pass",
  memory_write: () => "Saving that for later",
  WebSearch: () => "Searching the web",
  WebFetch: () => "Reading a page",
};

/**
 * The step line for the tool the turn is running now, or null. A step is running when
 * it's the turn's latest open call, with no text from the agent after it.
 */
export function runningAgentStepLine(blocks: readonly AnyBlock[]): string | null {
  const finished = new Set<string>();
  for (let index = blocks.length - 1; index >= 0; index -= 1) {
    const block = blocks[index]!;
    if (block.type === "text_chunk" || block.type === "text_done") return null;
    // A step left open by an earlier turn, such as one stopped mid-call, isn't this one's.
    if (
      block.type === "user_message" ||
      block.type === "response_start" ||
      block.type === "response_end"
    )
      return null;
    if (block.type === "tool_result") {
      finished.add(block.callId);
      continue;
    }
    if (block.type !== "tool_group") continue;
    for (let call = block.executions.length - 1; call >= 0; call -= 1) {
      const execution = block.executions[call]!;
      if (execution.output !== null || finished.has(execution.callId)) continue;
      const { tool } = splitToolName(execution.name);
      return Object.hasOwn(STEP_LINES, tool) ? STEP_LINES[tool]!(execution.arguments ?? {}) : null;
    }
    // Every call here is done; a parallel call in an earlier group may still run.
  }
  return null;
}
