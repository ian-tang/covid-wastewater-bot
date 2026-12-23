#!/usr/bin/env python3
"""Post the Field's Point (Providence) COVID-19 wastewater activity level to Slack.

Reads RIDOH's official per-plant activity level from its public Power BI
dashboard by replaying the request the dashboard itself makes. If RIDOH
rebuilds the dashboard, the request may stop working; the bot then fails
(and GitHub emails you) instead of posting a guess. If the dashboard has no
activity level (no new data), the bot posts that error message to Slack.

Environment variables:
  SLACK_WEBHOOK_URL  Slack incoming webhook. If missing, the message is printed instead.
"""
import json
import os
import re
import sys
import urllib.request
import uuid
from datetime import date, datetime

POWERBI_URL = "https://wabi-us-gov-virginia-api.analysis.usgovcloudapi.net/public/reports/querydata?synchronous=true"
RESOURCE_KEY = "0c92f480-5c1c-4acb-b3ff-71c037c5a52b"   # public key from the dashboard link
DATASET_ID = "7aacfec1-99b5-4234-8311-5ead31654d9e"
REPORT_ID = "8d8ea714-b024-413c-ab96-43a2b1054f36"
VISUAL_ID = "694dd3e35828d9aae62c"
MODEL_ID = 1816336
FACILITY = "'Field''s Point (Providence, North Providence, etc.)'"
PATHOGEN = "'SARS-CoV-2'"

STALE_AFTER_DAYS = 21  # add a note if the dashboard's week is older than this

# Level -> (circle, masks required). Masks are required at High and above.
LEVELS = {
    "Very Low": ("🟢", False),
    "Low": ("🟡", False),
    "Moderate": ("🟠", False),
    "High": ("🔴", True),
    "Very High": ("🟣", True),
}


def build_payload():
    """The same query the dashboard sends to show Field's Point's COVID level."""
    def measure(prop):
        return {"Measure": {"Expression": {"SourceRef": {"Source": "s"}}, "Property": prop},
                "Name": f"Site Information.{prop}"}

    def where(source, prop, value):
        return {"Condition": {"In": {
            "Expressions": [{"Column": {"Expression": {"SourceRef": {"Source": source}}, "Property": prop}}],
            "Values": [[{"Literal": {"Value": value}}]]}}}

    commands = {"Commands": [{"SemanticQueryDataShapeCommand": {
        "Query": {
            "Version": 2,
            "From": [
                {"Name": "s", "Entity": "Site Information", "Type": 0},
                {"Name": "f", "Entity": "Facility Crosswalk", "Type": 0},
                {"Name": "s1", "Entity": "Statewide WVALs", "Type": 0},
            ],
            "Select": [
                measure("WVAL_COVID_NewSite_DidNotReport_Text"),
                measure("WVAL_COVID_Transparent_background_no_data"),
                measure("AltText_COVID_WVAL_Level"),
            ],
            "Where": [where("f", "Display Name", FACILITY), where("s1", "Pathogen", PATHOGEN)],
        },
        "Binding": {"Primary": {"Groupings": [{"Projections": [0, 1, 2]}]}, "Version": 1},
        "ExecutionMetricsKind": 1,
    }}]}

    return {
        "version": "1.0.0",
        "queries": [{
            "Query": commands,
            "CacheKey": json.dumps(commands, separators=(",", ":")),
            "QueryId": "",
            "ApplicationContext": {"DatasetId": DATASET_ID,
                                   "Sources": [{"ReportId": REPORT_ID, "VisualId": VISUAL_ID}]},
        }],
        "cancelQueries": [],
        "modelId": MODEL_ID,
    }


def fetch_dashboard():
    req = urllib.request.Request(
        POWERBI_URL,
        data=json.dumps(build_payload()).encode("utf-8"),
        headers={
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json;charset=UTF-8",
            "Origin": "https://app.powerbigov.us",
            "Referer": "https://app.powerbigov.us/",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36",
            "X-PowerBI-ResourceKey": RESOURCE_KEY,
            "ActivityId": str(uuid.uuid4()),
            "RequestId": str(uuid.uuid4()),
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def all_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from all_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from all_strings(v)


LEVEL_PATTERN = "|".join(sorted(LEVELS, key=len, reverse=True))  # "Very High" before "High"
# The dashboard's text looks like: "The COVID-19 wastewater viral activity level for
# Field's Point (...) for the week of 11/15/2026-11/21/2026 is High"
SENTENCE = re.compile(
    rf"activity level for .*?Field.s Point.*?week of (?P<start>\d{{1,2}}/\d{{1,2}}/\d{{4}})\s*-\s*"
    rf"(?P<end>\d{{1,2}}/\d{{1,2}}/\d{{4}}) is (?P<level>{LEVEL_PATTERN})\b",
    re.IGNORECASE,
)


class NoDataError(ValueError):
    """The dashboard returned no activity level (no new data or a changed dashboard)."""


def find_level(response):
    """Return (level, week_end_date or None) from the dashboard's response."""
    data = [r.get("result", {}).get("data", {}).get("dsr") for r in response.get("results", [])]
    strings = [s for s in all_strings(data) if s.strip()]
    print("Values returned by the dashboard:", strings)

    # Normal case: the dashboard's sentence naming the plant, the week and the level.
    for s in strings:
        m = SENTENCE.search(s)
        if m:
            level = next(name for name in LEVELS if name.lower() == m["level"].lower())
            return level, datetime.strptime(m["end"], "%m/%d/%Y").date()

    # Fallback: a bare level word somewhere in the returned values.
    found = set()
    for s in strings:
        rest = s
        for name in sorted(LEVELS, key=len, reverse=True):
            if re.search(rf"\b{name}\b", rest, re.IGNORECASE):
                found.add(name)
                rest = re.sub(rf"\b{name}\b", "", rest, flags=re.IGNORECASE)
    if len(found) == 1:
        return found.pop(), None
    if not found:
        raise NoDataError("The dashboard returned no activity level for Field's Point (it may not "
                          "have reported this week, or the dashboard changed). Values: "
                          + json.dumps(strings)[:1500])
    raise ValueError(f"The dashboard returned more than one level {sorted(found)}; not posting. "
                     "Values: " + json.dumps(strings)[:1500])


def build_message(level, week_end=None):
    circle, masks = LEVELS[level]
    lines = [
        "*Providence wastewater: COVID-19*",
        f"Activity level: {level} {circle}",
        f"Masks: {'Required' if masks else 'Not required'}",
    ]
    if week_end and (date.today() - week_end).days > STALE_AFTER_DAYS:
        lines.append(f"_No new RIDOH data since the week ending {week_end:%b} {week_end.day}._")
    return "\n".join(lines)


def post_to_slack(webhook, text):
    body = json.dumps({"text": text}).encode("utf-8")
    req = urllib.request.Request(webhook, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Slack returned HTTP {resp.status}")


def main():
    webhook = os.environ.get("SLACK_WEBHOOK_URL")
    try:
        level, week_end = find_level(fetch_dashboard())
    except NoDataError as e:
        message = f"*Providence wastewater: COVID-19*\nNo new data from RIDOH's dashboard.\n{e}"
        if not webhook:
            print("\nNo SLACK_WEBHOOK_URL set, so here's the message instead:\n")
            print(message)
            return
        post_to_slack(webhook, message)
        print("Posted no-data notice.")
        return

    message = build_message(level, week_end)
    print(f"Field's Point COVID level from RIDOH's dashboard: {level}"
          + (f" (week ending {week_end})" if week_end else ""))

    if not webhook:
        print("\nNo SLACK_WEBHOOK_URL set, so here's the message instead:\n")
        print(message)
        return
    post_to_slack(webhook, message)
    print("Posted.")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
