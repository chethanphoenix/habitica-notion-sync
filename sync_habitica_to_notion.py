#!/usr/bin/env python3
"""
Sync Habitica todos to a Notion page as a daily section.

Two run modes:
- morning (9 AM): Fetch active todos, create @Today section with 3 columns (Tasks | Pending | Learnings).
- night (12 AM): Find today's section, mark completed tasks, add missing completed, move unfinished to Pending.

Usage:
  python sync_habitica_to_notion.py --run morning
  python sync_habitica_to_notion.py --run night

  Required env: HABITICA_USER_ID, HABITICA_API_TOKEN, NOTION_API_KEY, NOTION_PAGE_ID
"""

import argparse
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Optional
import requests

# --- Config ---
HABITICA_BASE = "https://habitica.com/api/v3"
NUM_COLUMNS = 3
NOTION_BASE = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"


def get_env(name: str) -> str:
    val = os.environ.get(name)
    if not val:
        raise SystemExit(f"Missing env: {name}")
    return val


def parse_notion_page_id(link_or_id: str) -> str:
    """Extract Notion page ID from a URL or raw ID (with or without hyphens)."""
    s = (link_or_id or "").strip()
    # URL: https://www.notion.so/Workspace-Title-abc123def456... or .../abc123...
    match = re.search(r"([a-f0-9]{32}|[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})", s, re.I)
    if match:
        return match.group(1).replace("-", "")
    raise SystemExit(f"Could not parse Notion page ID from: {link_or_id}")


# --- Habitica ---
HABITICA_HEADERS = {"x-client": "habitica-notion-sync"}


def _habitica_request(user_id: str, api_token: str, task_type: str) -> list[dict]:
    url = f"{HABITICA_BASE}/tasks/user"
    headers = {
        "x-api-user": user_id,
        "x-api-key": api_token,
        **HABITICA_HEADERS,
    }
    r = requests.get(url, params={"type": task_type}, headers=headers, timeout=30)
    r.raise_for_status()
    return r.json().get("data") or []


def fetch_habitica_todos(user_id: str, api_token: str) -> list[dict]:
    """Fetch active todo tasks (no dailies, no habits)."""
    return _habitica_request(user_id, api_token, "todos")


IST = timezone(timedelta(hours=5, minutes=30))


def today_ist_str() -> str:
    """Current date in IST (YYYY-MM-DD)."""
    return datetime.now(IST).date().isoformat()


def _completed_at_ist_date(ts) -> str:
    """Convert completedAt/dateCompleted (UTC) to IST date string (YYYY-MM-DD)."""
    if not ts:
        return ""
    if isinstance(ts, str):
        s = ts.replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return ts[:10] if len(ts) >= 10 else ""
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(IST).date().isoformat()
    if isinstance(ts, (int, float)):
        dt = datetime.fromtimestamp(ts / 1000 if ts > 1e12 else ts, tz=timezone.utc)
        return dt.astimezone(IST).date().isoformat()
    return ""


def fetch_habitica_completed_today(user_id: str, api_token: str, target_date_str: str) -> list[dict]:
    """Fetch completed todos and filter to those completed on the given date (in IST)."""
    data = _habitica_request(user_id, api_token, "completedTodos")

    def completed_on_date(t: dict) -> bool:
        ts = t.get("completedAt") or t.get("dateCompleted") or ""
        return _completed_at_ist_date(ts) == target_date_str

    return [t for t in data if completed_on_date(t)]


# --- Notion block builders ---


def rich_text(content: str) -> list[dict]:
    return [{"type": "text", "text": {"content": content[:2000]}}]


def heading_2(content: str) -> dict:
    return {"type": "heading_2", "heading_2": {"rich_text": rich_text(content)}}


def heading_2_with_date(today_str: str) -> dict:
    """Heading with @Today label and date as a Notion date annotation (mention)."""
    return {
        "type": "heading_2",
        "heading_2": {
            "rich_text": [
                {"type": "mention", "mention": {"type": "date", "date": {"start": today_str}}},
            ]
        },
    }


def to_do_block(content: str, checked: bool = False) -> dict:
    return {
        "type": "to_do",
        "to_do": {"rich_text": rich_text(content), "checked": checked},
    }


def toggle_block(label: str) -> dict:
    """Toggle block with label. Content appended separately (Notion may reject nested children at create)."""
    return {"type": "toggle", "toggle": {"rich_text": rich_text(label)}}


# --- Notion API ---


def notion_headers(api_key: str) -> dict:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Notion-Version": NOTION_VERSION,
    }


def append_block_children(
    api_key: str,
    block_id: str,
    children: list[dict],
    prepend: bool = False,
) -> list[dict]:
    """Append children to a block. Use prepend=True to insert at the beginning of the page."""
    url = f"{NOTION_BASE}/blocks/{block_id}/children"
    payload: dict = {"children": children}
    # position.type=start not supported in 2022-06-28; only "after" exists
    if prepend:
        payload["position"] = {"type": "start"}
    r = requests.patch(url, json=payload, headers=notion_headers(api_key), timeout=30)
    if r.status_code == 400 and prepend:
        del payload["position"]
        r = requests.patch(url, json=payload, headers=notion_headers(api_key), timeout=30)
    if not r.ok:
        try:
            err = r.json()
            msg = err.get("message", err.get("code", r.text))
        except Exception:
            msg = r.text
        raise SystemExit(f"Notion API {r.status_code}: {msg}")
    return r.json().get("results", [])


def get_block_children(api_key: str, block_id: str, page_size: int = 100) -> list[dict]:
    """Fetch children of a block (with pagination)."""
    url = f"{NOTION_BASE}/blocks/{block_id}/children"
    all_results: list[dict] = []
    params: dict = {"page_size": page_size}
    while True:
        r = requests.get(url, params=params, headers=notion_headers(api_key), timeout=30)
        if r.status_code == 404:
            raise SystemExit("Notion block/page not found.")
        r.raise_for_status()
        data = r.json()
        all_results.extend(data.get("results", []))
        if not data.get("has_more"):
            break
        params = {"page_size": page_size, "start_cursor": data.get("next_cursor", "")}
    return all_results


def update_block(api_key: str, block_id: str, payload: dict) -> dict:
    """Update a block (e.g. set to_do.checked)."""
    url = f"{NOTION_BASE}/blocks/{block_id}"
    r = requests.patch(url, json=payload, headers=notion_headers(api_key), timeout=30)
    if r.status_code == 404:
        raise SystemExit("Notion block not found.")
    r.raise_for_status()
    return r.json()


def build_column_list_block(num_columns: int = NUM_COLUMNS) -> dict:
    """Build a column_list block with the given number of empty columns."""
    return {
        "type": "column_list",
        "column_list": {
            "children": [
                {"type": "column", "column": {"children": []}}
                for _ in range(num_columns)
            ]
        },
    }


def build_column_list_with_content(tasks_blocks: list[dict]) -> dict:
    """Build column_list with Tasks, Pending, Learnings columns. No children on to_do (API rejects nested children at create)."""
    return {
        "type": "column_list",
        "column_list": {
            "children": [
                {"type": "column", "column": {"children": tasks_blocks}},
                {"type": "column", "column": {"children": [heading_2("Pending")]}},
                {"type": "column", "column": {"children": [heading_2("Learnings")]}},
            ]
        },
    }


# --- Sync logic ---


def _extract_rich_text(block: dict) -> str:
    """Extract plain text from rich_text in a block (to_do, heading_2, toggle, etc.)."""
    for key in ("to_do", "heading_2", "paragraph", "toggle"):
        if key in block:
            parts = block[key].get("rich_text", [])
            return "".join(p.get("plain_text", "") for p in parts)
    return ""


def _block_has_date_mention(block: dict, today_str: str) -> bool:
    """Check if a heading block contains a date mention matching today."""
    if "heading_2" not in block:
        return False
    for part in block["heading_2"].get("rich_text", []):
        if part.get("type") == "mention":
            mention = part.get("mention", {})
            if mention.get("type") == "date":
                start = (mention.get("date") or {}).get("start", "")
                if start[:10] == today_str:
                    return True
    return False


def find_todays_section(
    api_key: str,
    page_id: str,
    today_str: str,
) -> Optional[tuple[str, str, str, list[dict]]]:
    """
    Find today's section on the page. Returns (tasks_col_id, pending_col_id, learnings_col_id, tasks_col_children)
    or None if not found. tasks_col_children are all blocks in the Tasks column (heading, to_do, toggle, etc.).
    """
    page_blocks = get_block_children(api_key, page_id)
    for i, block in enumerate(page_blocks):
        if block.get("type") != "heading_2":
            continue
        if not _block_has_date_mention(block, today_str):
            continue
        # Next block should be column_list
        if i + 1 >= len(page_blocks):
            return None
        column_list_block = page_blocks[i + 1]
        if column_list_block.get("type") != "column_list":
            return None
        column_list_id = column_list_block["id"]
        columns = get_block_children(api_key, column_list_id)
        if len(columns) < 3:
            return None
        tasks_col_id = columns[0]["id"]
        pending_col_id = columns[1]["id"]
        learnings_col_id = columns[2]["id"]
        tasks_col_children = get_block_children(api_key, tasks_col_id)
        return (tasks_col_id, pending_col_id, learnings_col_id, tasks_col_children)
    return None


def build_tasks_column_blocks(habitica_todos: list[dict]) -> tuple[list[dict], list[list[dict]], list[Optional[str]]]:
    """Build blocks for Tasks column. Returns (blocks, checklists, notes_list). notes_list[i]=notes for task i or None."""
    blocks = [heading_2("Tasks")]
    checklists: list[list[dict]] = []
    notes_list: list[Optional[str]] = []
    for task in habitica_todos:
        text = (task.get("text") or "Untitled").strip() or "Untitled"
        notes = (task.get("notes") or "").strip() or None
        checklist = task.get("checklist") or []
        blocks.append(to_do_block(text, checked=False))
        if notes:
            blocks.append(toggle_block("Description"))
        notes_list.append(notes)
        checklists.append([
            to_do_block((item.get("text") or "").strip() or "Item", checked=bool(item.get("completed")))
            for item in checklist
        ])
    return blocks, checklists, notes_list


def create_daily_section(
    api_key: str,
    page_id: str,
    today_str: str,
    habitica_todos: list[dict],
) -> None:
    """
    Create @Today heading and column_list with all content in one request.
    Notion rejects nested children on to_do at create; append checklists in separate requests.
    """
    section_heading = heading_2_with_date(today_str)
    tasks_blocks, checklists, notes_list = build_tasks_column_blocks(habitica_todos)
    column_list_block = build_column_list_with_content(tasks_blocks)
    created = append_block_children(
        api_key,
        page_id,
        [section_heading, column_list_block],
        prepend=True,
    )
    if len(created) < 2:
        raise SystemExit("Failed to create heading or column_list on Notion.")
    # Append checklist to each to_do, and notes to each Description toggle
    column_list_id = created[1]["id"]
    columns = get_block_children(api_key, column_list_id)
    if len(columns) >= 1:
        tasks_col_children = get_block_children(api_key, columns[0]["id"])
        to_do_idx = 0
        for block in tasks_col_children:
            if block.get("type") == "to_do":
                if to_do_idx < len(checklists) and checklists[to_do_idx]:
                    append_block_children(api_key, block["id"], checklists[to_do_idx])
                to_do_idx += 1
            elif block.get("type") == "toggle" and to_do_idx > 0 and to_do_idx <= len(notes_list):
                notes = notes_list[to_do_idx - 1]
                if notes:
                    append_block_children(
                        api_key,
                        block["id"],
                        [{"type": "paragraph", "paragraph": {"rich_text": rich_text(notes[:2000])}}],
                    )


def _normalize_task_text(text: str) -> str:
    """Normalize task text for matching (strip, lowercase)."""
    return (text or "").strip().lower()


def run_morning_sync(
    user_id: str,
    api_token: str,
    notion_key: str,
    page_id: str,
    today_str: str,
) -> int:
    """
    9 AM run: Fetch active todos, create today's section with tasks in one request.
    Returns number of todos synced.
    """
    todos = fetch_habitica_todos(user_id, api_token)
    create_daily_section(notion_key, page_id, today_str, todos)
    return len(todos)


def run_night_sync(
    user_id: str,
    api_token: str,
    notion_key: str,
    page_id: str,
    today_str: str,
) -> tuple[int, int, int]:
    """
    12 AM run: Find today's section, update based on completed todos.
    - Mark Notion tasks as completed if in Habitica completed list
    - Add Habitica completed tasks not in Notion to Tasks column (checked)
    - Move Notion tasks not completed to Pending column
    Returns (marked_completed, added_completed, moved_to_pending).
    """
    completed = fetch_habitica_completed_today(user_id, api_token, today_str)
    # Habitica may use "text" or "content" for task label
    def _task_text(t: dict) -> str:
        return (t.get("text") or t.get("content") or "Untitled").strip() or "Untitled"
    completed_texts = {_normalize_task_text(_task_text(t)) for t in completed}

    section = find_todays_section(notion_key, page_id, today_str)
    if not section:
        raise SystemExit(f"No section found for today ({today_str}). Run morning sync first.")
    tasks_col_id, pending_col_id, _, tasks_col_children = section
    task_blocks = [b for b in tasks_col_children if b.get("type") == "to_do"]

    marked_completed = 0
    moved_to_pending = 0

    for block in task_blocks:
        text = _extract_rich_text(block)
        norm = _normalize_task_text(text)
        if norm in completed_texts:
            update_block(notion_key, block["id"], {"to_do": {"checked": True}})
            marked_completed += 1
        else:
            # Move to Pending: include Description toggle if present, archive both from Tasks
            idx = next(i for i, b in enumerate(tasks_col_children) if b["id"] == block["id"])
            next_block = tasks_col_children[idx + 1] if idx + 1 < len(tasks_col_children) else None
            notes = None
            toggle_to_archive = None
            if (
                next_block
                and next_block.get("type") == "toggle"
                and _extract_rich_text(next_block) == "Description"
            ):
                toggle_children = get_block_children(notion_key, next_block["id"])
                notes = (
                    "".join(_extract_rich_text(c) for c in toggle_children).strip() or None
                    if toggle_children
                    else None
                )
                toggle_to_archive = next_block

            blocks_to_append = [to_do_block(text, checked=False)]
            if notes:
                blocks_to_append.append(toggle_block("Description"))
            created = append_block_children(notion_key, pending_col_id, blocks_to_append)
            if notes and len(created) >= 2:
                append_block_children(
                    notion_key,
                    created[-1]["id"],
                    [{"type": "paragraph", "paragraph": {"rich_text": rich_text(notes[:2000])}}],
                )

            update_block(notion_key, block["id"], {"archived": True})
            if toggle_to_archive:
                update_block(notion_key, toggle_to_archive["id"], {"archived": True})
            moved_to_pending += 1

    # Add completed tasks not already in Notion (with Description toggle if notes exist)
    notion_task_texts = {_normalize_task_text(_extract_rich_text(b)) for b in task_blocks}
    added_completed = 0
    for task in completed:
        text = _task_text(task)
        if _normalize_task_text(text) not in notion_task_texts:
            blocks_to_append = [to_do_block(text, checked=True)]
            notes = (task.get("notes") or "").strip() or None
            if notes:
                blocks_to_append.append(toggle_block("Description"))
            created = append_block_children(
                notion_key,
                tasks_col_id,
                blocks_to_append,
            )
            if notes and len(created) >= 2:
                toggle_id = created[-1]["id"]
                append_block_children(
                    notion_key,
                    toggle_id,
                    [{"type": "paragraph", "paragraph": {"rich_text": rich_text(notes[:2000])}}],
                )
            added_completed += 1
            notion_task_texts.add(_normalize_task_text(text))  # avoid duplicates

    return (marked_completed, added_completed, moved_to_pending)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Sync Habitica todos to Notion. Run morning (9 AM) or night (12 AM)."
    )
    parser.add_argument(
        "--run",
        choices=["morning", "night"],
        required=True,
        help="morning: fetch active todos, create section. night: update from completed todos.",
    )
    parser.add_argument(
        "--date",
        metavar="YYYY-MM-DD",
        help="Override date (default: today for morning, yesterday for night).",
    )
    args = parser.parse_args()

    user_id = get_env("HABITICA_USER_ID")
    api_token = get_env("HABITICA_API_TOKEN")
    notion_key = get_env("NOTION_API_KEY")
    page_id = parse_notion_page_id(get_env("NOTION_PAGE_ID"))

    if args.date:
        target_str = args.date
    else:
        # Both morning (9 AM) and night (11:45 PM) use today in IST - same calendar day
        target_str = today_ist_str()

    if args.run == "morning":
        n = run_morning_sync(user_id, api_token, notion_key, page_id, target_str)
        print(f"Morning sync: added {n} active todos. Section @Today {target_str} created.")
    else:
        marked, added, moved = run_night_sync(user_id, api_token, notion_key, page_id, target_str)
        print(
            f"Night sync ({target_str}): marked {marked} completed, added {added} completed, "
            f"moved {moved} to Pending."
        )


if __name__ == "__main__":
    main()
