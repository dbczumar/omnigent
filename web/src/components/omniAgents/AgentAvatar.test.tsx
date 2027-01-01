import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { pip } from "@/components/pixelAvatars/avatars/pip";
import { AgentAvatar } from "./AgentAvatar";

describe("AgentAvatar", () => {
  it("draws the agent's stored pixel avatar", () => {
    const { container } = render(<AgentAvatar icon="pip" size={16} />);
    expect(container.querySelector("svg")?.getAttribute("data-pixel-avatar")).toBe(pip.seed);
  });

  it("keeps Omni's starfish, also from a server that sends no icon", () => {
    for (const props of [{ icon: "starfish" }, { icon: null, builtin: "omni" }]) {
      const { container, unmount } = render(<AgentAvatar {...props} size={16} />);
      expect(container.querySelector("img")).not.toBeNull();
      expect(container.querySelector("[data-pixel-avatar]")).toBeNull();
      unmount();
    }
  });

  it("falls back to a plain bot for an icon it doesn't know", () => {
    for (const icon of [null, "toString", "not-an-avatar"]) {
      const { container, unmount } = render(<AgentAvatar icon={icon} size={16} />);
      expect(container.querySelector("[data-pixel-avatar]")).toBeNull();
      expect(container.querySelector("svg.lucide-bot")).not.toBeNull();
      unmount();
    }
  });
});
