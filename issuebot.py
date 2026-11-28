"""Posts new comments on a GitHub issue to Telegram.

Reads the issue and its comments, compares them with issue-state.json, and
sends anything new to the chat in TELEGRAM_CHAT_ID. The comment author named
in SKIP_USER is ignored, so the bot never repeats your own words.
"""

import json
import os
import urllib.parse
import urllib.request

REPO = os.environ.get("REPO", "trustno1-coder/VIctory-NVIDIA")
ISSUE = os.environ.get("ISSUE", "1167")
SKIP_USER = os.environ.get("SKIP_USER", "den21153")
STATE_FILE = "issue-state.json"

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]


def get_json(url):
    request = urllib.request.Request(
        url, headers={"User-Agent": "issue-watch", "Accept": "application/vnd.github+json"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def send(text):
    data = urllib.parse.urlencode(
        {"chat_id": CHAT_ID, "text": text, "disable_web_page_preview": "true"}
    ).encode()
    request = urllib.request.Request(
        "https://api.telegram.org/bot%s/sendMessage" % TOKEN, data=data
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.status


def main():
    try:
        with open(STATE_FILE, encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        state = {"last_id": 0, "state": None}

    try:
        issue = get_json("https://api.github.com/repos/%s/issues/%s" % (REPO, ISSUE))
        comments = get_json(
            "https://api.github.com/repos/%s/issues/%s/comments?per_page=100" % (REPO, ISSUE)
        )
    except Exception as error:  # network or rate limit: next run tries again
        print("GitHub: %s" % error)
        return

    last_id = int(state.get("last_id") or 0)
    others = [c for c in comments if (c.get("user") or {}).get("login") != SKIP_USER]
    fresh = [c for c in others if c["id"] > last_id]
    newest = max([c["id"] for c in others] + [last_id])

    lines = []
    for comment in fresh[-3:]:
        body = " ".join((comment.get("body") or "").split())[:600]
        lines.append("@%s: %s" % (comment["user"]["login"], body))
    if state.get("state") and issue.get("state") != state["state"]:
        lines.append("Issue #%s is now %s" % (ISSUE, issue["state"]))

    state = {"last_id": newest, "state": issue.get("state")}
    with open(STATE_FILE, "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=1)

    if not lines:
        print("nothing new")
        return

    text = "GitHub: %s\n\n%s\n\nhttps://github.com/%s/issues/%s" % (
        REPO.split("/")[-1],
        "\n\n".join(lines),
        REPO,
        ISSUE,
    )
    try:
        print("sent", send(text))
    except Exception as error:
        print("Telegram: %s" % error)


if __name__ == "__main__":
    main()
