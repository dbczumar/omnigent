import { describe, expect, it } from "vitest";

import { usageModelName } from "./usageModelName";

describe("usageModelName", () => {
  it.each([
    ["claude-opus-5-5", "Claude Opus 5.5"],
    ["claude-sonnet-5", "Claude Sonnet 5"],
    ["gateway-claude-haiku-4-5", "Claude Haiku 4.5"],
    ["main.default.claude-opus-5-5", "Claude Opus 5.5"],
    ["us.anthropic.claude-sonnet-4-5-20250929-v1:0", "Claude Sonnet 4.5"],
    ["anthropic/claude-opus-4-8", "Claude Opus 4.8"],
    ["claude-opus-4@20250514", "Claude Opus 4"],
    ["system.ai.claude-opus-4-8[1m]", "Claude Opus 4.8 1M"],
  ])("names the stock Claude id %s %j", (id, name) => {
    expect(usageModelName(id)).toBe(name);
  });

  it.each([
    ["gpt-5.2-codex", "GPT-5.2 Codex"],
    ["openai/gpt-5.4-mini", "GPT-5.4 Mini"],
    ["gpt-4o", "GPT-4o"],
    ["gpt-5-2025-08-07", "GPT-5"],
    ["gpt-oss-120b", "GPT OSS 120b"],
    ["gemini-2.5-pro", "Gemini 2.5 Pro"],
    ["claude-3-5-sonnet-20241022", "Claude 3.5 Sonnet"],
    ["my-custom-finetune-v2", "My Custom Finetune v2"],
    ["acme/custom_model", "Custom Model"],
  ])("spells the id %s as words: %j", (id, name) => {
    expect(usageModelName(id)).toBe(name);
  });

  it("reads an id with nothing to spell as itself, and an empty id as Unknown", () => {
    expect(usageModelName("v1:0")).toBe("v1:0");
    expect(usageModelName("  ")).toBe("Unknown");
  });
});
