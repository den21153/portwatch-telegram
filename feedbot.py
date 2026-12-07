"""PortWatch VI -> Telegram: news and the pinned post.

Two sources, one bot:

* the RSS feed at /news/feed.xml - the site's news articles;
* /data/pinned.json - the pinned message from the site's creator (4lwayz).

Only new entries are sent. Translations to Russian go through Google's public
translate endpoint and fall back to the original text when it fails. Everything
already sent is remembered in state.json, which the workflow commits back.

Environment:
    TELEGRAM_TOKEN    bot token from @BotFather
    TELEGRAM_CHAT_ID  where to send (your chat id)

Flags:
    --dry-run         print messages instead of sending, and use a scratch state

Standard library only.
"""

import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

FEED_URL = "https://portwatch-vi.xyz/news/feed.xml"
PINNED_URL = "https://portwatch-vi.xyz/data/pinned.json"
SITE_URL = "https://portwatch-vi.xyz"
STATE_FILE = "state.json"
MAX_SEEN = 300
MAX_SUMMARY_CHARS = 2500

DRY_RUN = "--dry-run" in sys.argv
TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
if DRY_RUN:
    STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.dryrun.json")

_TRANSLATIONS: dict[str, str] = {}


def esc(value: str) -> str:
    return html.escape(value or "", quote=False)


def fingerprint(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "portwatch-telegram/1.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


def translate_chunk(text: str) -> str:
    query = urllib.parse.urlencode(
        {"client": "gtx", "sl": "en", "tl": "ru", "dt": "t", "q": text}
    )
    raw = fetch(f"https://translate.googleapis.com/translate_a/single?{query}")
    data = json.loads(raw)
    result = "".join(part[0] for part in data[0] if part and part[0])
    if not result.strip():
        raise RuntimeError("empty translation")
    return result


def translate_chunk_backup(text: str) -> str:
    """Second free provider, used when Google throttles a burst of requests."""
    query = urllib.parse.urlencode({"q": text, "langpair": "en|ru"})
    raw = fetch(f"https://api.mymemory.translated.net/get?{query}")
    data = json.loads(raw)
    result = html.unescape(((data.get("responseData") or {}).get("translatedText") or "")).strip()
    if not result or "MYMEMORY WARNING" in result.upper() or "QUERY LENGTH LIMIT" in result.upper():
        raise RuntimeError("backup translator refused")
    return result


def split_for_translation(text: str, limit: int = 900) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks, current = [], ""
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if current and len(current) + len(sentence) + 1 > limit:
            chunks.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        chunks.append(current)
    return chunks


def translate(text: str) -> str:
    """English -> Russian. Google first, a second free provider next, the
    original text as the last resort."""
    text = (text or "").strip()
    if not text:
        return text
    if text in _TRANSLATIONS:
        return _TRANSLATIONS[text]

    for provider in (translate_chunk, translate_chunk_backup):
        for attempt in range(2):
            try:
                time.sleep(1.0)  # the public endpoints throttle bursts
                result = " ".join(
                    provider(chunk) for chunk in split_for_translation(text)
                ).strip()
                if result:
                    _TRANSLATIONS[text] = result
                    return result
            except Exception as error:  # noqa: BLE001 - translation is best effort
                print(
                    f"{provider.__name__} attempt {attempt + 1} failed: {error}",
                    file=sys.stderr,
                )
                time.sleep(1.5)

    _TRANSLATIONS[text] = text
    return text


def parse_feed(raw: bytes) -> list[dict]:
    root = ET.fromstring(raw)
    items = []
    for node in root.iter("item"):
        guid = (node.findtext("guid") or node.findtext("link") or "").strip()
        if not guid:
            continue
        items.append(
            {
                "guid": guid,
                "title": (node.findtext("title") or "").strip(),
                "link": (node.findtext("link") or "").strip(),
                "summary": (node.findtext("description") or "").strip(),
                "category": (node.findtext("category") or "").strip(),
            }
        )
    return items


def load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as handle:
            data = json.load(handle)
    except (FileNotFoundError, json.JSONDecodeError):
        data = {}
    data.setdefault("initialized", False)
    data.setdefault("seen", [])
    data.setdefault("pinned", "")
    return data


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def send(text: str) -> None:
    print("[send] " + text.replace("\n", " ")[:100])
    if DRY_RUN:
        print("--- would send ---")
        print(text)
        print()
        return
    payload = urllib.parse.urlencode(
        {
            "chat_id": CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
    ).encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=payload
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = json.load(response)
    if not body.get("ok"):
        raise RuntimeError(f"telegram error: {body}")


def format_news(item: dict) -> str:
    parts = [f"<b>{esc(translate(item['title']))}</b>"]
    if item["category"]:
        parts.append(f"<i>{esc(item['category'])}</i>")
    summary = translate(item["summary"])
    if len(summary) > MAX_SUMMARY_CHARS:
        summary = summary[:MAX_SUMMARY_CHARS].rstrip() + "…"
    if summary:
        parts.append(esc(summary))
    parts.append(item["link"])
    return "\n\n".join(parts)


def fetch_pinned() -> dict | None:
    try:
        return json.loads(fetch(PINNED_URL))
    except Exception as error:  # noqa: BLE001 - the pinned post is optional
        print(f"pinned unavailable: {error}", file=sys.stderr)
        return None


def pinned_key(pinned: dict) -> str:
    text = (pinned.get("text") or "").strip()
    updated = (pinned.get("updated") or "").strip()
    return updated or fingerprint(text)


def pinned_message(state: dict, pinned: dict | None) -> str | None:
    if not pinned or not pinned.get("show", True):
        return None
    text = (pinned.get("text") or "").strip()
    if not text:
        return None
    key = pinned_key(pinned)
    if key == state.get("pinned"):
        return None
    state["pinned"] = key
    name = (pinned.get("name") or "4lwayz").strip()

    return (
        f"<b>{esc(name)} · PortWatch</b>\n\n"
        f"{esc(translate(text))}\n\n"
        f"{SITE_URL}/"
    )


def main() -> int:
    if not DRY_RUN and not (TOKEN and CHAT_ID):
        print(
            "TELEGRAM_TOKEN and TELEGRAM_CHAT_ID must be set "
            "(repository Settings -> Secrets -> Actions), or run with --dry-run",
            file=sys.stderr,
        )
        return 2

    items = parse_feed(fetch(FEED_URL))
    pinned = fetch_pinned()
    state = load_state()

    if not state["initialized"]:
        state["seen"] = [item["guid"] for item in items][:MAX_SEEN]
        state["initialized"] = True
        if pinned:
            state["pinned"] = pinned_key(pinned)
        save_state(state)
        send(
            "<b>PortWatch VI</b>: уведомления включены.\n\n"
            f"Новостей в ленте сейчас: {len(items)}. "
            "Дальше буду присылать только новые статьи и закреплённые сообщения 4lwayz."
        )
        return 0

    sent = 0

    message = pinned_message(state, pinned)
    if message:
        send(message)
        sent += 1
        if not DRY_RUN:
            time.sleep(1.2)

    seen = set(state["seen"])
    fresh_news = [item for item in items if item["guid"] not in seen]
    for item in reversed(fresh_news):
        send(format_news(item))
        sent += 1
        if not DRY_RUN:
            time.sleep(1.2)
    if fresh_news:
        state["seen"] = ([item["guid"] for item in fresh_news] + state["seen"])[:MAX_SEEN]

    save_state(state)
    print(f"sent {sent} message(s)" if sent else "no new items")
    return 0


if __name__ == "__main__":
    sys.exit(main())
