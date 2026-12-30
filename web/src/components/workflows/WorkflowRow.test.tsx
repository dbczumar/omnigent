import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { SavedWorkflow } from "@/hooks/useSavedWorkflows";
import {
  composite,
  contrastRatio,
  type ParsedColor,
  parseColor,
  type Rgb,
} from "@/lib/colorContrast";
import type * as RoutingModule from "@/lib/routing";
import { PALETTES } from "@/lib/themePalette";

import { WorkflowRow } from "./WorkflowRow";

const navigate = vi.fn();
vi.mock("@/lib/routing", async (importOriginal) => {
  const actual = await importOriginal<typeof RoutingModule>();
  return { ...actual, useNavigate: () => navigate };
});

const WORKFLOW: SavedWorkflow = {
  id: "6f1c2b9a4d8e4f30a1b2c3d4e5f60718",
  name: "Fix flaky tests",
  description: "Reruns the suite and files an issue for each flaky test.",
};

function renderRow(workflow: SavedWorkflow = WORKFLOW, automationsEnabled = true) {
  const handlers = {
    onRun: vi.fn(),
    onCreateAutomation: vi.fn(),
    onClone: vi.fn(),
    onDelete: vi.fn(),
  };
  render(
    <WorkflowRow
      workflow={workflow}
      {...handlers}
      onCreateAutomation={automationsEnabled ? handlers.onCreateAutomation : undefined}
    />,
  );
  return handlers;
}

const openMenu = () =>
  fireEvent.pointerDown(screen.getByTestId("workflow-row-menu"), { button: 0 });
const itemNames = () => screen.getAllByRole("menuitem").map((item) => item.textContent);

describe("WorkflowRow", () => {
  afterEach(() => {
    cleanup();
    navigate.mockClear();
  });

  it("opens the workflow's page, but not from its menu", () => {
    renderRow();

    fireEvent.click(screen.getByRole("button", { name: "Open Fix flaky tests" }));
    expect(navigate).toHaveBeenCalledWith(`/workflows/${WORKFLOW.id}`);
    navigate.mockClear();
    openMenu();
    fireEvent.click(screen.getByTestId("workflow-run"));
    expect(navigate).not.toHaveBeenCalled();
  });

  it("shows the name and description, without a time", () => {
    renderRow();

    expect(screen.getByText("Fix flaky tests")).toBeInTheDocument();
    expect(
      screen.getByText("Reruns the suite and files an issue for each flaky test."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Updated/)).toBeNull();
  });

  it.each([false, true])("offers available actions in the ⋯ menu (automations=%s)", (enabled) => {
    const { onRun, onCreateAutomation, onClone, onDelete } = renderRow(WORKFLOW, enabled);

    expect(screen.getByRole("button", { name: "Actions for Fix flaky tests" })).toBeInTheDocument();
    openMenu();
    expect(itemNames()).toEqual(
      enabled ? ["Run", "Create automation", "Clone", "Delete"] : ["Run", "Clone", "Delete"],
    );
    fireEvent.click(screen.getByTestId("workflow-run"));
    expect(onRun).toHaveBeenCalledWith(WORKFLOW);

    if (enabled) {
      openMenu();
      fireEvent.click(screen.getByTestId("workflow-create-automation"));
      expect(onCreateAutomation).toHaveBeenCalledWith(WORKFLOW);
    } else {
      expect(onCreateAutomation).not.toHaveBeenCalled();
    }

    openMenu();
    fireEvent.click(screen.getByTestId("workflow-clone"));
    expect(onClone).toHaveBeenCalledWith(WORKFLOW);

    openMenu();
    fireEvent.click(screen.getByTestId("workflow-delete"));
    expect(onDelete).toHaveBeenCalledWith(WORKFLOW);
  });

  it.each([false, true])("offers the same actions on right-click (automations=%s)", (enabled) => {
    const { onRun, onClone } = renderRow(WORKFLOW, enabled);

    fireEvent.contextMenu(screen.getByTestId("workflow-row"));
    expect(itemNames()).toEqual(
      enabled ? ["Run", "Create automation", "Clone", "Delete"] : ["Run", "Clone", "Delete"],
    );
    fireEvent.click(screen.getByTestId("workflow-run"));
    expect(onRun).toHaveBeenCalledWith(WORKFLOW);

    fireEvent.contextMenu(screen.getByTestId("workflow-row"));
    fireEvent.click(screen.getByTestId("workflow-clone"));
    expect(onClone).toHaveBeenCalledWith(WORKFLOW);
  });

  describe("description contrast", () => {
    const DRAFT: SavedWorkflow = { ...WORKFLOW, is_draft: true };
    const omni = PALETTES.find((palette) => palette.id === "omni");
    if (!omni) throw new Error("omni palette missing");

    // parseColor reads #rgb and #rrggbb; the light muted token is #rrggbbaa.
    const readColor = (value: string): ParsedColor => {
      const hexWithAlpha = /^#([0-9a-f]{6})([0-9a-f]{2})$/i.exec(value);
      if (!hexWithAlpha) return parseColor(value);
      return {
        rgb: parseColor(`#${hexWithAlpha[1]}`).rgb,
        alpha: Number.parseInt(hexWithAlpha[2], 16) / 255,
      };
    };
    const withOpacity = (color: ParsedColor, percent: number | undefined): ParsedColor => ({
      rgb: color.rgb,
      alpha: color.alpha * (percent === undefined ? 1 : percent / 100),
    });

    // The rendered description's muted-foreground opacity modifier, if any.
    const descriptionOpacity = () => {
      const description = screen.getByText(WORKFLOW.description);
      const match = /(?:^|\s)text-muted-foreground(?:\/(\d+))?(?:\s|$)/.exec(description.className);
      expect(match, description.className).not.toBeNull();
      return match?.[1] === undefined ? undefined : Number(match[1]);
    };

    it.each([
      ["saved", WORKFLOW],
      ["draft", DRAFT],
    ])("keeps the %s description at 4.5:1 in light mode, at rest and hovered", (_kind, row) => {
      renderRow(row);
      const tokens = omni.tokens.light;
      const card = composite(readColor(tokens.card), [255, 255, 255]);
      const hovered = composite(withOpacity(readColor(tokens.muted), 40), card);
      const text = withOpacity(readColor(tokens.mutedForeground), descriptionOpacity());

      for (const surface of [card, hovered] as Rgb[]) {
        expect(contrastRatio(composite(text, surface), surface)).toBeGreaterThanOrEqual(4.5);
      }
    });

    it("keeps the description at 4.5:1 on the dark card", () => {
      renderRow();
      const tokens = omni.tokens.dark;
      const page = parseColor(tokens.background).rgb;
      const card = composite(readColor(tokens.card), page);
      const text = withOpacity(readColor(tokens.mutedForeground), descriptionOpacity());

      expect(contrastRatio(composite(text, card), card)).toBeGreaterThanOrEqual(4.5);
    });
  });
});
