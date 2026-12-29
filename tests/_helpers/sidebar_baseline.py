"""The sidebar UI tests start from, rather than the fork's shipped defaults.

The fork's shipped sidebar hides New session and Workflows under More and starts the
Sessions list collapsed. Like the web unit tests (web/src/test/sidebarNavDefaults.ts),
UI tests start from the whole sidebar as a stored choice, set only when absent so a
test's own collapse or hide survives its reloads. A test marked
``sidebar_product_default`` keeps the shipped defaults.
"""

from __future__ import annotations

WHOLE_SIDEBAR_INIT_SCRIPT = """
for (const key of ['omnigent:sidebar-hidden-nav-items', 'omnigent:collapsed-sidebar-sections']) {
  if (window.localStorage.getItem(key) === null) window.localStorage.setItem(key, '[]');
}
"""
