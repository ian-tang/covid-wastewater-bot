#!/usr/bin/env python3
"""Post the Field's Point (Providence) COVID-19 wastewater activity level to Slack.

RIDOH's sheet gives weekly virus concentrations for each plant but no per-plant
activity level, so this estimates one the way CDC does: compare this week's
concentration to the plant's 24-month baseline, then apply RIDOH's thresholds.
Uses only the Python standard library.

Environment variables:
  SLACK_WEBHOOK_URL  Slack incoming webhook. If missing, the message is printed instead.
"""
import csv
import io
import json
import math
import os
import statistics
import sys
import urllib.request
from datetime import date, datetime

SHEET_ID = "11V0JArSliGkhbHULYS1G22tSvIdJwqYpuxWdbMLnRJU"
FACILITY_GID = "1927225614"  # the "Concentration by Facility" tab
SHEET_URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=csv&gid={FACILITY_GID}"
PATHOGEN = "SARS-CoV-2"

# RIDOH's SARS-CoV-2 thresholds: (upper limit, level, circle, masks required).
LEVELS = [
    (2.6, "Very Low", "🟢", False),
    (4.9, "Low", "🟡", False),
    (7.9, "Moderate", "🟠", False),
    (11.6, "High", "🔴", True),
    (math.inf, "Very High", "🟣", True),
]
BASELINE_DAYS = 730    # 24 months
MIN_WEEKS = 8          # too little history to set a baseline below this
STALE_AFTER_DAYS = 21  # add a note if the newest data is older than this


def is_fields_point(name):
    n = name.lower().replace("’", "'")
    return "field" in n and "point" in n


def week_end(week):
    """'11/10/2024-11/16/2024' -> the Saturday that ends the week."""
    return datetime.strptime(week.split("-")[-1].strip(), "%m/%d/%Y").date()


def fetch_rows():
    """Return [(week_end_date, concentration)] for Field's Point COVID, oldest first."""
    req = urllib.request.Request(SHEET_URL, headers={"User-Agent": "ri-wastewater-slack-bot"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        rows = list(csv.reader(io.StringIO(resp.read().decode("utf-8-sig"))))

    for i, row in enumerate(rows):
        if row and row[0].strip().lower() == "week":
            header = [c.strip().lower() for c in row]
            body = rows[i + 1:]
            break
    else:
        raise ValueError("Couldn't find the sheet's header row; the layout may have changed.")

    def col(test, label):
        for i, h in enumerate(header):
            if test(h):
                return i
        raise ValueError(f"Couldn't find the {label} column; the layout may have changed.")

    c_week = col(lambda h: h == "week", "Week")
    c_path = col(lambda h: "pathogen" in h, "Pathogen")
    c_fac = col(lambda h: "facility" in h or "wwtf" in h, "Facility")
    c_conc = col(lambda h: h.startswith("wastewater concentration"), "Wastewater Concentration")

    found = {}
    for row in body:
        row = [c.strip() for c in row] + [""] * len(header)
        if row[c_path] != PATHOGEN or not is_fields_point(row[c_fac]):
            continue
        try:
            end = week_end(row[c_week])
            conc = float(row[c_conc].replace(",", ""))
        except ValueError:
            continue  # blank week or unexpected text
        if conc > 0:
            found[end] = conc
    if not found:
        raise ValueError("No Field's Point SARS-CoV-2 concentrations found in the sheet.")
    return sorted(found.items())


def activity_level(rows):
    """CDC's method: e ** (standard deviations above the 10th-percentile baseline of log concentrations)."""
    latest_end, current = rows[-1]
    window = [c for end, c in rows if (latest_end - end).days < BASELINE_DAYS]
    if len(window) < MIN_WEEKS:
        raise ValueError(f"Only {len(window)} weeks of data; need {MIN_WEEKS} to set a baseline.")

    logs = sorted(math.log10(c) for c in window)
    pos = (len(logs) - 1) * 0.10
    lo, hi = math.floor(pos), math.ceil(pos)
    baseline = logs[lo] + (logs[hi] - logs[lo]) * (pos - lo)
    sd = statistics.stdev(logs)
    if sd == 0:
        raise ValueError("Concentrations haven't varied, so no level can be calculated.")

    wval = math.exp((math.log10(current) - baseline) / sd)
    return next(level for level in LEVELS if wval <= level[0]), wval


def build_message(rows):
    (_, name, circle, masks), _ = activity_level(rows)
    latest_end = rows[-1][0]
    lines = [
        "*Providence wastewater: COVID-19*",
        f"Activity level: {name} {circle}",
        f"Masks: {'Required' if masks else 'Not required'}",
    ]
    if (date.today() - latest_end).days > STALE_AFTER_DAYS:
        lines.append(f"_No new RIDOH data since the week ending {latest_end:%b} {latest_end.day}._")
    return "\n".join(lines)


def post_to_slack(webhook, text):
    body = json.dumps({"text": text}).encode("utf-8")
    req = urllib.request.Request(webhook, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Slack returned HTTP {resp.status}")


def main():
    rows = fetch_rows()
    message = build_message(rows)
    (_, name, _, _), wval = activity_level(rows)
    print(f"Week ending {rows[-1][0]}: {name} (WVAL {wval:.2f})")

    webhook = os.environ.get("SLACK_WEBHOOK_URL")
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
