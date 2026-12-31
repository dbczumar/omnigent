import { describe, expect, it } from "vitest";
import type { AnyBlock, BlockContext } from "@/lib/blocks";
import { runningAgentStepLine } from "./agentRunningStep";

const ctx: BlockContext = {
  agent: null,
  depth: 0,
  turn: 1,
  timestamp: 0,
  responseId: "resp_1",
  itemId: null,
};

function call(name: string, args: Record<string, unknown> = {}, output: string | null = null) {
  return {
    name,
    arguments: args,
    argsSummary: "",
    callId: `call_${name}`,
    agentName: "agent",
    executedBy: "client" as const,
    output,
  };
}

function group(...executions: ReturnType<typeof call>[]): AnyBlock {
  return { type: "tool_group", ctx, executions, iteration: 0 };
}

const said: AnyBlock = { type: "text_chunk", ctx, text: "Got it." } as AnyBlock;

describe("runningAgentStepLine", () => {
  it("names a running automation setup in plain words, with its name", () => {
    const blocks = [
      said,
      group(call("mcp__omnigent__sys_scheduled_task_create", { name: "Slack DMs to me" })),
    ];
    expect(runningAgentStepLine(blocks)).toBe("Setting up an automation: Slack DMs to me");
  });

  it("names each job step while it runs", () => {
    expect(runningAgentStepLine([group(call("mcp__omnigent__sys_scheduled_task_run"))])).toBe(
      "Running a first pass",
    );
    expect(
      runningAgentStepLine([group(call("mcp__omnigent__omnigent_factory__omni_mandate_edit"))]),
    ).toBe("Taking on the job");
  });

  it("says nothing once the step has a result, or the agent is talking again", () => {
    const running = group(call("sys_scheduled_task_run"));
    const result = {
      type: "tool_result",
      ctx,
      name: "sys_scheduled_task_run",
      callId: "call_sys_scheduled_task_run",
      agentName: "agent",
      output: "ok",
    } as AnyBlock;
    expect(runningAgentStepLine([running, result])).toBeNull();
    expect(runningAgentStepLine([group(call("sys_scheduled_task_run", {}, "ok"))])).toBeNull();
    expect(runningAgentStepLine([running, said])).toBeNull();
  });

  it("names the parallel call still running once the newest one is done", () => {
    const blocks = [
      group(call("sys_scheduled_task_create", { name: "Slack mentions of me" })),
      group(call("sys_scheduled_task_list", {}, "[]")),
    ];
    expect(runningAgentStepLine(blocks)).toBe("Setting up an automation: Slack mentions of me");
  });

  it("leaves a step an earlier turn left open out of the next turn", () => {
    const stopped = group(call("sys_scheduled_task_run"));
    const nextTurn = { type: "response_start", ctx, model: "m", responseId: "resp_2" } as AnyBlock;
    expect(runningAgentStepLine([stopped, nextTurn])).toBeNull();
  });

  it("keeps an unlisted tool unnamed, so no tool name or id reaches the person", () => {
    expect(runningAgentStepLine([group(call("Bash", { command: "ls" }))])).toBeNull();
    expect(runningAgentStepLine([group(call("mcp__linear__get_issue", { id: "X-1" }))])).toBeNull();
    expect(runningAgentStepLine([])).toBeNull();
  });
});
