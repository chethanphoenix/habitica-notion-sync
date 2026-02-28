# Habitica → Notion daily sync

Appends a daily section to a Notion page with your Habitica **todos** (tasks only; no dailies or habits). Each task becomes a Notion to-do; Habitica checklist items become nested subtasks.

## Setup

### 1. Habitica API

- Go to [Habitica → Settings → API](https://habitica.com/user/settings/api).
- Copy your **User ID** and **API Token**.

### 2. Notion integration

- Go to [Notion → Settings → Integrations](https://www.notion.so/my-integrations) and create an integration.
- Copy the **Internal Integration Token**.
- Open the Notion page where you want the daily section and **share** it with the integration (⋯ or Share → Add connections → your integration).

### 3. Environment

```bash
export HABITICA_USER_ID="your-user-id"
export HABITICA_API_TOKEN="your-api-token"
export NOTION_API_KEY="your-notion-integration-token"
```

Or use a `.env` file (do not commit it) and load it before running (e.g. `set -a && source .env && set +a`).

## Usage

```bash
cd scripts/habitica-notion-sync
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python sync_habitica_to_notion.py "https://www.notion.so/Your-Page-abc123..."
```

You can pass either a full Notion page URL or just the page ID.

The script will:

1. Fetch all **todo** tasks from Habitica (no dailies, no habits).
2. Append a new section at the **top** of the given Notion page with:
   - A heading: **@Today YYYY-MM-DD**
   - Three columns: **Tasks** | **Pending** | **Learnings**
   - Under Tasks: one to-do per Habitica task; each task’s checklist becomes indented subtasks.
   - Pending and Learnings are empty headings for you to fill in.

## Note on “top” of the page

Notion’s API only supports **appending** blocks to a page. So the new section is added after existing content. If the page is used only for this daily log, it will appear as the only (or latest) content. To have the new section appear above existing blocks, you would need a different approach (e.g. a template page duplicated each day).

## Running daily

- **macOS/Linux:** add a cron entry, e.g. `0 8 * * * cd /path/to/scripts/habitica-notion-sync && ./sync_habitica_to_notion.py "YOUR_PAGE_URL"`.
- **GitHub Actions:** run the script on a schedule with secrets for the env vars and the Notion page URL.
