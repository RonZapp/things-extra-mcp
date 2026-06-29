#!/usr/bin/env python3
"""
things_extra.py — MCP server: extra Things 3 tools via direct SQLite access

Reads directly from the Things 3 SQLite database, bypassing the AppleScript
layer used by the standard Things MCP. This gives access to capabilities the
standard MCP can't provide — starting with true "modified since" awareness.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
INSTALL
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. Create a virtual environment and install the MCP SDK (one-time):

       python3 -m venv ~/.venvs/things-extra
       ~/.venvs/things-extra/bin/pip install mcp

2. Register in ~/Library/Application Support/Claude/claude_desktop_config.json,
   pointing directly at the venv's python3 binary and this file:

       {
         "mcpServers": {
           "things-extra": {
             "command": "/path/to/venv/bin/python3",
             "args": ["/path/to/things_extra.py"]
           }
         }
       }

   Replace /path/to/venv with wherever you created the venv
   (e.g. ~/.venvs/things-extra) and /path/to/things_extra.py
   with the full path to this file.

3. Restart Claude Desktop.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
USAGE
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
get_changes_since(since="2026-06-29T08:15:00+00:00")

Returns all TMTask rows with userModificationDate after that moment,
formatted as readable text. Pass the timestamp from your last check
(e.g. things_last_checked from a state.json) to get only what's new.
"""

import glob
import os
import sqlite3
from datetime import datetime, timezone

from mcp.server.fastmcp import FastMCP

# ──────────────────────────────────────────────────────────
# Timestamp helpers
# Things stores creationDate / userModificationDate / stopDate
# as plain Unix timestamps (seconds since 1970-01-01 UTC).
# deadline and startDate use a packed integer: YYYYYYYYYYYMMMMDDDDD0000000
# ──────────────────────────────────────────────────────────

def _unix_to_iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _iso_to_unix(iso: str) -> float:
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return dt.timestamp()


def _things_date_to_iso(td: int | None) -> str | None:
    """Decode Things' packed date integer to YYYY-MM-DD."""
    if not td:
        return None
    year  = (td & 0b111111111110000000000000000) >> 16
    month = (td & 0b000000000001111000000000000) >> 12
    day   = (td & 0b000000000000000111110000000) >> 7
    return f"{year:04d}-{month:02d}-{day:02d}"


# ──────────────────────────────────────────────────────────
# Database location
# ──────────────────────────────────────────────────────────
_DB_CANDIDATES = [
    # Things 3.15.16+ layout
    "~/Library/Group Containers/JLMPQHK86H.com.culturedcode.ThingsMac"
    "/ThingsData-*/Things Database.thingsdatabase/main.sqlite",
    # older layout
    "~/Library/Group Containers/JLMPQHK86H.com.culturedcode.ThingsMac"
    "/Things Database.thingsdatabase/main.sqlite",
]


def _find_db() -> str:
    for pattern in _DB_CANDIDATES:
        expanded = os.path.expanduser(pattern)
        if "*" in expanded:
            matches = glob.glob(expanded)
            if matches:
                return matches[0]
        elif os.path.exists(expanded):
            return expanded
    raise RuntimeError(
        "Things 3 database not found. "
        "Expected at ~/Library/Group Containers/JLMPQHK86H.com.culturedcode.ThingsMac/..."
    )


# ──────────────────────────────────────────────────────────
# Lookup maps
# ──────────────────────────────────────────────────────────
_STATUS = {0: "incomplete", 3: "completed", 2: "cancelled"}
_TYPE   = {0: "task", 1: "project", 2: "heading"}
_ICON   = {"completed": "✓", "cancelled": "✗", "incomplete": "○"}


# ──────────────────────────────────────────────────────────
# Query + format
# ──────────────────────────────────────────────────────────
def _query(since_unix: float, exclude_trashed: bool) -> list[dict]:
    db  = _find_db()
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row

    # Trashing is itself a modification worth reporting, so trashed items are
    # included by default. Pass exclude_trashed=True to suppress them.
    trashed_clause = "AND trashed = 0" if exclude_trashed else ""

    sql = f"""
        SELECT uuid, title, status, type, notes,
               userModificationDate, creationDate,
               startDate, deadline, stopDate,
               trashed, project, area
        FROM TMTask
        WHERE userModificationDate > ?
        {trashed_clause}
        ORDER BY userModificationDate ASC
    """
    try:
        rows = con.execute(sql, (since_unix,)).fetchall()
    finally:
        con.close()

    results = []
    for r in rows:
        results.append({
            "uuid":         r["uuid"],
            "title":        r["title"] or "(untitled)",
            "status":       _STATUS.get(r["status"], str(r["status"])),
            "type":         _TYPE.get(r["type"], str(r["type"])),
            "notes":        r["notes"],
            "modified":     _unix_to_iso(r["userModificationDate"]),
            "created":      _unix_to_iso(r["creationDate"]),
            "start":        _things_date_to_iso(r["startDate"]),
            "due":          _things_date_to_iso(r["deadline"]),
            "completed":    _unix_to_iso(r["stopDate"]),
            "trashed":      bool(r["trashed"]),
            "project_uuid": r["project"],
            "area_uuid":    r["area"],
        })
    return results


def _format(items: list[dict], since_iso: str) -> str:
    if not items:
        return f"No changes found since {since_iso}."

    lines = [f"{len(items)} item(s) changed since {since_iso}:\n"]
    for item in items:
        icon     = _ICON.get(item["status"], "?")
        type_tag = f"[{item['type']}] " if item["type"] != "task" else ""
        lines.append(f"{icon} {type_tag}{item['title']}")
        lines.append(f"   uuid:     {item['uuid']}")
        lines.append(f"   status:   {item['status']}")
        lines.append(f"   modified: {item['modified']}")
        if item["trashed"]:
            lines.append(    "   trashed:  true")
        if item["status"] == "completed" and item["completed"]:
            lines.append(f"   completed:{item['completed']}")
        if item["due"]:
            lines.append(f"   due:      {item['due']}")
        if item["start"]:
            lines.append(f"   start:    {item['start']}")
        if item["project_uuid"]:
            lines.append(f"   project:  {item['project_uuid']}")
        if item["area_uuid"]:
            lines.append(f"   area:     {item['area_uuid']}")
        if item["notes"]:
            preview = item["notes"][:300] + ("…" if len(item["notes"]) > 300 else "")
            lines.append(f"   notes:    {preview}")
        lines.append("")

    return "\n".join(lines)


# ──────────────────────────────────────────────────────────
# MCP server
# ──────────────────────────────────────────────────────────
mcp = FastMCP("things-extra")


@mcp.tool()
def get_changes_since(since: str, exclude_trashed: bool = False) -> str:
    """Return all Things 3 tasks and projects whose userModificationDate is
    after the given timestamp. Catches edits, reschedules, status changes,
    moves, completions, and trashes that the standard Things MCP cannot detect.
    Reads directly from the Things SQLite database in read-only mode.

    Args:
        since: ISO-8601 timestamp, e.g. '2026-06-29T08:15:00+00:00'.
               All items modified after this moment are returned.
               Tip: store things_last_checked in state.json and pass it here.
        exclude_trashed: Exclude trashed items. Defaults to False — trashed
                         items are included because trashing is a modification.
    """
    since_unix = _iso_to_unix(since)
    items      = _query(since_unix, exclude_trashed)
    return _format(items, since)


# ──────────────────────────────────────────────────────────
# Entrypoint
# ──────────────────────────────────────────────────────────
if __name__ == "__main__":
    mcp.run()
