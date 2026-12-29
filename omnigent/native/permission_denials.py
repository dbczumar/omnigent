"""Denial reasons a native permission hook gives when nobody answered its web prompt.

Claude Code shows the reason to the model as the tool's result, so each says
plainly that the user did not reject the call. The web UI also finds these
sentences in a stored tool result to rebuild the card's outcome after a reload;
keep them in step with ``web/src/lib/itemsToBlocks.ts``.
"""

# The user pressed Stop while the prompt was waiting.
STOPPED_PERMISSION_REQUEST_REASON = (
    "The user stopped this turn before answering the permission request for this tool call. "
    "They did not reject it. Don't retry it; wait for the user's next message."
)

# The prompt ended without an answer: its wait expired or the connection to the
# server was lost after the card was shown.
UNANSWERED_PERMISSION_REQUEST_REASON = (
    "The permission request for this tool call ended before the user answered it. "
    "They did not reject it. Don't retry it; tell the user the request expired and wait "
    "for their reply."
)
