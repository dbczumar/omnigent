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
            "before you ask anyone about it. It returns the one question to ask the person; "
            "ask it as written, then carry on with what you can reach. Never ask the person "
            "to run a command or sign in for you some other way."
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
                            "description": (
                                "The workspace, such as 'https://workspace.example.com'."
                            ),
                            "minLength": 1,
                            "maxLength": 255,
                        }
                    },
                    "required": ["host"],
                    "additionalProperties": False,
                },
            },
        }
