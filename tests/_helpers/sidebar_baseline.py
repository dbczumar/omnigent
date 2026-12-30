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

#: A first visit is sent to Omni's landing; UI tests start on the plain home page instead,
#: unless marked ``first_visit_product_default``.
FIRST_VISIT_DONE_INIT_SCRIPT = "window.localStorage.setItem('omnigent:first-visit-done', '1')"
