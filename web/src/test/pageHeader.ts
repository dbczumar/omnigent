import { within } from "@testing-library/react";
import { expect } from "vitest";

/** Asserts a page renders the shared header: its title, its subtitle and, if given, its New button. */
export function expectSharedPageHeader({
  title,
  subtitle,
  newButton,
}: {
  title: string;
  subtitle: string;
  newButton?: string;
}) {
  const header = document.querySelector<HTMLElement>('[data-testid="page-header"]');
  expect(header).not.toBeNull();
  if (header === null) return;
  const heading = within(header).getByRole("heading", { level: 1, name: title });
  expect(heading).toHaveClass("text-2xl", "font-medium");
  expect(within(header).getByText(subtitle)).toHaveClass("text-ui", "text-muted-foreground");
  if (newButton === undefined) return;
  const button = within(header).getByRole("button", { name: newButton });
  expect(button).toHaveClass("shrink-0", "max-md:h-11");
  expect(button.querySelector("svg.lucide-plus")).not.toBeNull();
}
