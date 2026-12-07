"""Turn Slack conversations into a portable .zip (Markdown transcript + attachments).

Nothing here depends on Bolt, so it can be tested with a fake client.
"""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterable

import requests

PAGE = 200  # max page size for conversations.* methods


# ---------------------------------------------------------------- fetching

def fetch_thread(client, channel: str, thread_ts: str) -> list[dict]:
    """Every message in a thread, parent first."""
    msgs, cursor = [], None
    while True:
        resp = client.conversations_replies(channel=channel, ts=thread_ts, limit=PAGE, cursor=cursor)
        msgs.extend(resp["messages"])
        cursor = (resp.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            return msgs


def fetch_channel(client, channel: str, oldest: float,
                  on_progress: Callable[[int], None] = lambda n: None) -> list[dict]:
    """Top-level messages since `oldest`, each followed by its thread replies, oldest first."""
    top, cursor = [], None
    while True:
        resp = client.conversations_history(channel=channel, oldest=str(oldest), limit=PAGE, cursor=cursor)
        top.extend(resp["messages"])
        on_progress(len(top))
        cursor = (resp.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            break

    out = []
    for msg in sorted(top, key=lambda m: float(m["ts"])):
        out.append(msg)
        if msg.get("reply_count"):
            replies = fetch_thread(client, channel, msg["ts"])
            out.extend(r for r in replies if r["ts"] != msg["ts"])
        on_progress(len(out))
    return out


def find_thread_root(client, channel: str, ts: str) -> str:
    """Given any message ts (parent or reply), return the thread's root ts."""
    resp = client.conversations_replies(channel=channel, ts=ts, limit=1)
    first = resp["messages"][0]
    return first.get("thread_ts", first["ts"])


# ---------------------------------------------------------------- rendering

class NameCache:
    """Resolves user ids to display names, one API call per user."""

    def __init__(self, client):
        self.client, self.names = client, {}

    def __call__(self, user_id: str | None) -> str:
        if not user_id:
            return "unknown"
        if user_id not in self.names:
            try:
                u = self.client.users_info(user=user_id)["user"]
                p = u.get("profile", {})
                self.names[user_id] = p.get("display_name") or p.get("real_name") or u.get("name") or user_id
            except Exception:
                self.names[user_id] = user_id
        return self.names[user_id]


def slack_to_markdown(text: str, name_of: Callable[[str], str]) -> str:
    """Convert Slack mrkdwn tokens into readable Markdown."""
    text = re.sub(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>", lambda m: "@" + name_of(m.group(1)), text)
    text = re.sub(r"<#C[A-Z0-9]+\|([^>]*)>", r"#\1", text)
    text = re.sub(r"<!(here|channel|everyone)[^>]*>", r"@\1", text)
    text = re.sub(r"<(https?://[^|>]+)\|([^>]+)>", r"[\2](\1)", text)
    text = re.sub(r"<(https?://[^>]+)>", r"\1", text)
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def fmt_ts(ts: str) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def safe_name(name: str) -> str:
    return re.sub(r"[^\w.\- ]", "_", name).strip() or "file"


# ---------------------------------------------------------------- packing

@dataclass
class PackResult:
    zip_bytes: bytes
    messages: int
    files_saved: int
    files_skipped: list[str] = field(default_factory=list)


def download(url: str, token: str) -> bytes:
    r = requests.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=60)
    r.raise_for_status()
    if r.headers.get("content-type", "").startswith("text/html"):
        # Slack serves a login page instead of the file when the scope is missing.
        raise RuntimeError("got an HTML page instead of the file (missing files:read scope?)")
    return r.content


def build_zip(messages: Iterable[dict], title: str, name_of: Callable[[str], str],
              fetch_file: Callable[[str], bytes], max_file_bytes: int,
              max_total_bytes: int) -> PackResult:
    """Render messages to transcript.md and bundle their attachments into a zip."""
    messages = list(messages)
    lines = [f"# {title}", "", f"_Archived by Packrat on {fmt_ts(str(datetime.now(timezone.utc).timestamp()))}_", ""]
    buf = io.BytesIO()
    saved, skipped, total = 0, [], 0

    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for m in messages:
            is_reply = m.get("thread_ts") and m["thread_ts"] != m["ts"]
            if m.get("user"):
                who = name_of(m["user"])
            else:
                who = m.get("username") or m.get("bot_profile", {}).get("name", "bot")
            prefix = "> " if is_reply else ""
            lines.append(f"{prefix}**{who}** · {fmt_ts(m['ts'])}")
            body = slack_to_markdown(m.get("text", ""), name_of)
            for ln in body.splitlines() or [""]:
                lines.append(f"{prefix}{ln}")

            for f in m.get("files", []):
                label = f.get("name") or f.get("title") or f.get("id", "file")
                url, size = f.get("url_private_download"), f.get("size", 0)
                reason = None
                if not url:
                    reason = "no download link (external or deleted file)"
                elif size > max_file_bytes:
                    reason = f"too large ({size // 1_048_576} MB)"
                elif total + size > max_total_bytes:
                    reason = "archive size cap reached"
                if reason:
                    skipped.append(f"{label}: {reason}")
                    lines.append(f"{prefix}📎 {label} _(not saved: {reason})_")
                    continue
                try:
                    data = fetch_file(url)
                except Exception as e:  # keep going; one bad file shouldn't sink the archive
                    skipped.append(f"{label}: {e}")
                    lines.append(f"{prefix}📎 {label} _(download failed)_")
                    continue
                path = f"attachments/{f.get('id', saved)}_{safe_name(label)}"
                zf.writestr(path, data)
                total += len(data)
                saved += 1
                lines.append(f"{prefix}📎 [{label}]({path.replace(' ', '%20')})")
            lines.append("")

        zf.writestr("transcript.md", "\n".join(lines))
    return PackResult(buf.getvalue(), len(messages), saved, skipped)
