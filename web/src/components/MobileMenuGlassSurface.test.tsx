import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PHONE_SOLID_SURFACE } from "@/lib/phoneSolidSurface";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "./ui/dropdown-menu";

const isMobile = vi.hoisted(() => ({ value: true }));
vi.mock("@/hooks/useIsMobileViewport", () => ({ useIsMobileViewport: () => isMobile.value }));

afterEach(() => {
  cleanup();
  isMobile.value = true;
});

function openMenu() {
  render(
    <DropdownMenu open modal={false}>
      <DropdownMenuTrigger>More actions</DropdownMenuTrigger>
      <DropdownMenuContent>
        <DropdownMenuItem>Copy link</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>,
  );
  expect(screen.getByRole("menuitem", { name: "Copy link" })).toBeInTheDocument();
  return document.querySelector<HTMLElement>(".mobile-menu-glass-layer");
}

describe("MobileMenuGlassSurface", () => {
  it("backs a phone menu with the solid card color, so chat text can't show through", () => {
    const layer = openMenu();
    expect(layer).toHaveClass(PHONE_SOLID_SURFACE);
    expect(layer!.querySelector<HTMLElement>(".omni-glass-surface")!.style.background).toContain(
      "var(--omni-glass-background",
    );
  });

  it("adds no layer on desktop, where the menu is already solid", () => {
    isMobile.value = false;
    expect(openMenu()).toBeNull();
  });
});
