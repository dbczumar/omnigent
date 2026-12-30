import { describe, expect, it } from "vitest";

import { agentOfFolder } from "./agentFolder";
import type { OmniAgent } from "./omniAgentsApi";

function agent(projectId: string, name: string): OmniAgent {
  return { id: `agent-${projectId}`, project_id: projectId, name } as OmniAgent;
}

const releaseNotes = agent("a4d1f584e2b94c0f8d1e2f3a4b5c6d7e", "Release Notes");
const triage = agent("1a2b3c4d5e6f47089a0b1c2d3e4f5a6b", "Triage");
const agents = [releaseNotes, triage];

describe("agentOfFolder", () => {
  it("finds the agent whose folder still has its placeholder name", () => {
    expect(agentOfFolder("/home/me/omni-agents/new-agent-a4d1f584", agents)).toBe(releaseNotes);
    expect(agentOfFolder("~/omni-agents/new-agent-a4d1f584", agents)).toBe(releaseNotes);
  });

  it("finds an agent whose name made no slug", () => {
    expect(agentOfFolder("/home/me/omni-agents/1a2b3c4d", agents)).toBe(triage);
  });

  it("leaves other folders alone", () => {
    expect(agentOfFolder("/home/me/code/new-agent-a4d1f584", agents)).toBeUndefined();
    expect(agentOfFolder("/home/me/omni-agents/notes-ffffffff", agents)).toBeUndefined();
    expect(agentOfFolder("/home/me/omni-agents/xa4d1f584", agents)).toBeUndefined();
    expect(agentOfFolder("/home/me/omni-agents", agents)).toBeUndefined();
    expect(agentOfFolder(null, agents)).toBeUndefined();
    expect(agentOfFolder("/home/me/omni-agents/new-agent-a4d1f584", undefined)).toBeUndefined();
  });
});
