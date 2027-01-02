// The kind of action a shell approval runs, as the server classifies it from the
// command's parsed words (see omnigent/policies/builtins/shell_action_category.py).

const SHELL_ACTION_LABELS = {
  remove_temporary_files: "Remove temporary or cache files",
  remove_files: "Remove files",
  git_push: "Push changes to Git",
  git: "Run a Git operation",
  network_request: "Make a network request",
  move_or_copy_files: "Move or copy files",
  system_command: "Run a system command",
} as const;

export type ShellActionCategory = keyof typeof SHELL_ACTION_LABELS;

/** The category a request's `action_category` names, or null for none the UI knows. */
export function shellActionCategoryFromWire(raw: unknown): ShellActionCategory | null {
  return typeof raw === "string" && Object.hasOwn(SHELL_ACTION_LABELS, raw)
    ? (raw as ShellActionCategory)
    : null;
}

/** Plain-language name of a shell action; a request without a category runs a system command. */
export function shellActionLabel(category: ShellActionCategory | null | undefined): string {
  return SHELL_ACTION_LABELS[category ?? "system_command"];
}
