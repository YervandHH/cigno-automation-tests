from datetime import datetime

import requests

from utils import config

DEFAULT_JQL = "issuetype = Bug ORDER BY updated DESC"
DEFAULT_FIELDS = [
    "summary",
    "status",
    "priority",
    "assignee",
    "reporter",
    "created",
    "updated",
    "issuetype",
    "project",
    "resolution",
    "resolutiondate",
]


def fetch_bugs(jql: str = DEFAULT_JQL, fields: list[str] | None = None) -> list[dict]:
    if not config.JIRA_EMAIL or not config.JIRA_API_TOKEN:
        raise RuntimeError("JIRA_EMAIL / JIRA_API_TOKEN not set — add them to .env.shared")

    url = f"{config.JIRA_BASE_URL}/rest/api/3/search/jql"
    auth = (config.JIRA_EMAIL, config.JIRA_API_TOKEN)
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    fields = fields or DEFAULT_FIELDS

    issues: list[dict] = []
    next_page_token = None
    while True:
        payload = {"jql": jql, "fields": fields, "maxResults": 100}
        if next_page_token:
            payload["nextPageToken"] = next_page_token
        response = requests.post(url, json=payload, auth=auth, headers=headers, timeout=30)
        response.raise_for_status()
        data = response.json()
        issues.extend(data.get("issues", []))
        next_page_token = data.get("nextPageToken")
        if not next_page_token or not data.get("issues"):
            break
    return issues


def _resolution_time_str(created: str | None, resolutiondate: str | None) -> str:
    if not created or not resolutiondate:
        return ""
    seconds = (datetime.fromisoformat(resolutiondate) - datetime.fromisoformat(created)).total_seconds()
    if seconds < 0:
        return ""
    days, remainder = divmod(int(seconds), 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes = remainder // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def summarize_bug(issue: dict) -> dict:
    fields = issue.get("fields", {})
    created = fields.get("created")
    resolutiondate = fields.get("resolutiondate")
    return {
        "key": issue.get("key"),
        "summary": fields.get("summary"),
        "status": (fields.get("status") or {}).get("name"),
        "priority": (fields.get("priority") or {}).get("name"),
        "assignee": ((fields.get("assignee") or {}).get("displayName")),
        "reporter": ((fields.get("reporter") or {}).get("displayName")),
        "created": created,
        "updated": fields.get("updated"),
        "resolutiondate": resolutiondate,
        "resolution_time": _resolution_time_str(created, resolutiondate),
        "project": ((fields.get("project") or {}).get("key")),
        "resolution": ((fields.get("resolution") or {}).get("name")),
        "url": f"{config.JIRA_BASE_URL}/browse/{issue.get('key')}",
    }


def fetch_report_bugs(project_keys: list[str], done_within_days: int = 2) -> dict[str, list[dict]]:
    bugs_by_project: dict[str, list[dict]] = {}
    for key in project_keys:
        jql = (
            f"project = {key} AND issuetype = Bug AND "
            f"(status != Done OR resolutiondate >= -{done_within_days}d) "
            "ORDER BY status ASC, updated DESC"
        )
        bugs_by_project[key] = [summarize_bug(issue) for issue in fetch_bugs(jql=jql)]
    return bugs_by_project
