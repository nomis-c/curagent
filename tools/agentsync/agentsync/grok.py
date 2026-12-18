"""Grok Build tool names and toolInput path keys.

Step 0 of the build plan: these are the names this Grok Build session uses,
plus the aliases other Grok routes and presets send to hooks.
"""

from __future__ import annotations

# File-edit / write / delete tools. Match every spelling a hook may see.
EDIT_TOOL_NAMES = (
    "search_replace",  # Grok shell / daemon edit tool
    "hashline_edit",  # alternate edit toolset
    "write",  # Grok write / create
    "StrReplace",  # Cursor preset
    "Write",  # Cursor preset / daemon display name
    "Edit",  # Claude alias
    "MultiEdit",  # Claude alias
    "Delete",
)

# Shell tools. Agents also change files with sed, redirects, and similar.
SHELL_TOOL_NAMES = (
    "run_terminal_command",
    "run_terminal_cmd",
    "Shell",
    "Bash",
)

# Keys that hold a file path in toolInput, in preference order.
# Cursor-preset StrReplace and Write use "path". Claude-style tools use "file_path".
PATH_KEYS = (
    "path",
    "file_path",
    "target_file",
    "filePath",
    "target_notebook",
)

EDIT_TOOLS_REGEX = (
    r"^(search_replace|hashline_edit|write|StrReplace|Write|Edit|MultiEdit|Delete)$"
)
SHELL_TOOL_REGEX = r"^(run_terminal_command|run_terminal_cmd|Shell|Bash)$"
POST_TOOL_REGEX = (
    r"^(search_replace|hashline_edit|write|StrReplace|Write|Edit|MultiEdit|Delete|"
    r"run_terminal_command|run_terminal_cmd|Shell|Bash)$"
)


def is_edit_tool(name: str | None) -> bool:
    return bool(name) and name in EDIT_TOOL_NAMES


def is_shell_tool(name: str | None) -> bool:
    return bool(name) and name in SHELL_TOOL_NAMES
