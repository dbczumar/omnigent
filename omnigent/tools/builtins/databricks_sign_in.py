"""Tool a session calls when its work needs a Databricks workspace it isn't signed in to."""

from __future__ import annotations

from typing import Any

from omnigent.tools.base import Tool


class SysDatabricksSignInTool(Tool):
    """Schema-only tool; the runner checks whether the workspace can be signed in to here."""

    @classmethod
    def name(cls) -> str:
        """Return the tool name."""
        return "sys_databricks_sign_in"

    @classmethod
    def description(cls) -> str:
        """Return the LLM-facing description."""
        return (
            "Call when your work needs a Databricks workspace you aren't signed in to, "
            "before you ask anyone about it. Returns `ask`, the one question for the person, "
            "and `outcome`: refused, allowed or unavailable."
        )

    def get_schema(self) -> dict[str, Any]:
        """Return the OpenAI-format schema."""
        return {
            "type": "function",
            "function": {
                "name": self.name(),
                "description": self.description(),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "host": {
                            "type": "string",
                            "description": "The workspace's address or host name.",
                            "minLength": 1,
                            "maxLength": 255,
                        }
                    },
                    "required": ["host"],
                    "additionalProperties": False,
                },
            },
        }
