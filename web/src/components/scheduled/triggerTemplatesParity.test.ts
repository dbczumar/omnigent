// The Python renderer (omnigent/server/scheduled/trigger_templates.py) must match these prompts.
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import {
  encodeTriggerPrompt,
  type TriggerConfig,
  type TriggerConfigContext,
} from "./triggerTemplates";

interface ParityCase {
  name: string;
  config: TriggerConfig;
  ctx: TriggerConfigContext;
  prompt: string;
}

// Vitest runs from web/, so the fixture sits one level up. import.meta.url is not a file URL
// under every test environment, so it can't anchor the path.
const fixturePath = resolve(process.cwd(), "..", "tests", "fixtures", "trigger_prompts.json");

describe("trigger prompt parity with the Python renderer", () => {
  const cases = JSON.parse(readFileSync(fixturePath, "utf8")) as ParityCase[];

  it("loads the fixture", () => {
    expect(cases.length).toBeGreaterThan(0);
  });

  if (process.env.UPDATE_TRIGGER_PROMPTS === "1") {
    it("rewrites the fixture prompts from the TypeScript renderer", () => {
      for (const testCase of cases) {
        testCase.prompt = encodeTriggerPrompt(testCase.config, testCase.ctx);
      }
      writeFileSync(fixturePath, `${JSON.stringify(cases, null, 2)}\n`);
    });
  }

  for (const testCase of cases) {
    it(testCase.name, () => {
      expect(encodeTriggerPrompt(testCase.config, testCase.ctx)).toBe(testCase.prompt);
    });
  }
});
