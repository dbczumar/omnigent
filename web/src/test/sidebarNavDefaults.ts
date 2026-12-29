// Most tests exercise the sidebar with every nav row shown and every section open. The
// shipped defaults hide New session, Workflows and Usage under More and collapse Sessions; tests
// of those defaults call `restoreShippedSidebarDefaults` first. Literal keys, so this
// helper loads no app modules.
const HIDDEN_NAV_ITEMS_KEY = "omnigent:sidebar-hidden-nav-items";
const COLLAPSED_SECTIONS_KEY = "omnigent:collapsed-sidebar-sections";

/** Show every nav row and expand every section, as stored choices. */
export function showWholeSidebarForTests(): void {
  try {
    globalThis.localStorage?.setItem(HIDDEN_NAV_ITEMS_KEY, "[]");
    globalThis.localStorage?.setItem(COLLAPSED_SECTIONS_KEY, "[]");
  } catch {
    // No storage in this environment.
  }
}

/** Drop those choices, so the sidebar uses its shipped defaults. */
export function restoreShippedSidebarDefaults(): void {
  globalThis.localStorage?.removeItem(HIDDEN_NAV_ITEMS_KEY);
  globalThis.localStorage?.removeItem(COLLAPSED_SECTIONS_KEY);
}
