"""Copy Isabel's hand-entered weekly Story numbers from Notion into the repo.

Each week has one "Story 1 — <date>" row in Zenie Posts. Isabel types each
Story's views into "Views per Story" (a formula turns them into "Avg Views per
Story") and fills in "Story Interactions (week total)" from Instagram Insights. The drafting routine can't safely call Notion before it emails the
week's bundle (a hanging MCP call has killed runs before), so this Sunday step
writes the numbers to reports/story_numbers.json, which the routine reads from
the public repo in Step 0. Never fails the workflow.
"""
import json, os, urllib.request

NOTION_TOKEN = os.environ.get("NOTION_TOKEN", "")
NOTION_DB = "24e014f9d62c43b2b47444072b7eff95"
VIEWS, INTER = "Avg Views per Story", "Story Interactions (week total)"


def main():
    if not NOTION_TOKEN:
        print("export_story_numbers: NOTION_TOKEN not set — skipping")
        return
    body = {"page_size": 100,
            "filter": {"property": "Post Type", "select": {"equals": "Story"}},
            "sorts": [{"property": "Week", "direction": "descending"}]}
    req = urllib.request.Request(
        f"https://api.notion.com/v1/databases/{NOTION_DB}/query",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {NOTION_TOKEN}", "Notion-Version": "2022-06-28",
                 "Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        rows = json.load(r).get("results", [])

    weeks = []
    for row in rows:
        p = row.get("properties", {})
        week = ((p.get("Week") or {}).get("date") or {}).get("start")
        v = p.get(VIEWS) or {}
        views = (v.get("formula") or {}).get("number") if v.get("type") == "formula" else v.get("number")
        inter = (p.get(INTER) or {}).get("number")
        if week and (views is not None or inter is not None):
            weeks.append({"week": week, "avg_views_per_story": views, "interactions_week_total": inter})

    os.makedirs("reports", exist_ok=True)
    with open("reports/story_numbers.json", "w") as f:
        json.dump({"note": "Hand-entered weekly Story totals. Read as a multi-week trend only.",
                   "weeks": weeks[:8]}, f, indent=2)
    print(f"reports/story_numbers.json written ({len(weeks)} weeks with numbers)")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"export_story_numbers: skipped ({e})")
