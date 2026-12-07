"""Packrat: save Slack threads and channels (with their files) before they disappear.

  * React to any message with :package:  -> the whole thread comes back as a .zip in that thread
  * /packrat [days]                       -> the channel's last N days (default 30) as a .zip

Runs in Socket Mode, so no public URL is needed.
"""
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from dotenv import load_dotenv
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk.errors import SlackApiError
from slack_sdk.http_retry.builtin_handlers import RateLimitErrorRetryHandler

import archive

load_dotenv()
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("packrat")

BOT_TOKEN = os.environ["SLACK_BOT_TOKEN"]
TRIGGER_EMOJI = os.environ.get("PACKRAT_EMOJI", "package")
MAX_FILE = int(os.environ.get("PACKRAT_MAX_FILE_MB", "50")) * 1_048_576
MAX_TOTAL = int(os.environ.get("PACKRAT_MAX_TOTAL_MB", "200")) * 1_048_576
DEFAULT_DAYS, MAX_DAYS = 30, 365

app = App(token=BOT_TOKEN)
# Big channels mean many API calls; back off and retry on HTTP 429 instead of failing.
app.client.retry_handlers.append(RateLimitErrorRetryHandler(max_retry_count=5))

# Slack wants an ack within 3 seconds, and an archive can take minutes,
# so listeners only ack and hand the real work to this pool.
workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="pack")
in_flight: set[str] = set()
in_flight_lock = threading.Lock()


class Progress:
    """One status message that is edited as the job moves, at most every 2 s."""

    def __init__(self, client, channel, thread_ts, text):
        self.client, self.channel, self.last = client, channel, 0.0
        self.ts = client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=text)["ts"]

    def update(self, text, force=False):
        if force or time.monotonic() - self.last > 2:
            self.last = time.monotonic()
            try:
                self.client.chat_update(channel=self.channel, ts=self.ts, text=text)
            except SlackApiError as e:
                log.warning("progress update failed: %s", e.response["error"])


def run_job(key, client, channel, reply_ts, title, fetch, filename):
    """Fetch -> zip -> upload, reporting progress in a single message."""
    progress = None
    try:
        progress = Progress(client, channel, reply_ts, "📦 Packing… gathering messages")
        messages = fetch(lambda n: progress.update(f"📦 Packing… {n} messages so far"))
        if not messages:
            progress.update("📦 Nothing to pack: no messages in that range.", force=True)
            return

        progress.update(f"📦 Packing… {len(messages)} messages, downloading files", force=True)
        result = archive.build_zip(
            messages, title, archive.NameCache(client),
            fetch_file=lambda url: archive.download(url, BOT_TOKEN),
            max_file_bytes=MAX_FILE, max_total_bytes=MAX_TOTAL,
        )

        summary = f"📦 Packed {result.messages} messages and {result.files_saved} files."
        if result.files_skipped:
            summary += f" Skipped {len(result.files_skipped)}:\n• " + "\n• ".join(result.files_skipped[:10])
        client.files_upload_v2(
            channel=channel, thread_ts=reply_ts, file=result.zip_bytes,
            filename=filename, title=title, initial_comment=summary,
        )
        progress.update("📦 Done ✅", force=True)
    except SlackApiError as e:
        err = e.response.get("error")
        log.exception("job %s failed", key)
        if progress:
            hint = " Invite me with `/invite @Packrat` first." if err == "not_in_channel" else ""
            progress.update(f"📦 Couldn't finish: `{err}`.{hint}", force=True)
    except Exception as e:
        log.exception("job %s failed", key)
        if progress:
            progress.update(f"📦 Couldn't finish: {e}", force=True)
    finally:
        with in_flight_lock:
            in_flight.discard(key)


def start(key, *args) -> bool:
    """Queue a job unless the same one is already running."""
    with in_flight_lock:
        if key in in_flight:
            return False
        in_flight.add(key)
    workers.submit(run_job, key, *args)
    return True


def stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")


@app.event("reaction_added")
def on_reaction(event, client):
    item = event.get("item", {})
    if event.get("reaction") != TRIGGER_EMOJI or item.get("type") != "message":
        return
    channel = item["channel"]
    root = archive.find_thread_root(client, channel, item["ts"])
    start(
        f"thread:{channel}:{root}", client, channel, root,
        f"Thread from {archive.fmt_ts(root)}",
        lambda progress: archive.fetch_thread(client, channel, root),
        f"thread-{root.replace('.', '-')}-{stamp()}.zip",
    )


@app.command("/packrat")
def on_command(ack, command, client, respond):
    arg = (command.get("text") or "").strip()
    if arg in ("help", "?"):
        ack(f"React to a message with :{TRIGGER_EMOJI}: to archive its thread, "
            f"or run `/packrat [days]` to archive this channel (default {DEFAULT_DAYS}, max {MAX_DAYS}).")
        return
    try:
        days = int(arg) if arg else DEFAULT_DAYS
        if not 1 <= days <= MAX_DAYS:
            raise ValueError
    except ValueError:
        ack(f"Give me a number of days between 1 and {MAX_DAYS}, e.g. `/packrat 90`.")
        return
    ack(f"On it: packing the last {days} days of this channel. I'll post the file here.")

    channel = command["channel_id"]
    try:  # join public channels on our own; private ones still need an /invite
        client.conversations_join(channel=channel)
    except SlackApiError:
        pass

    oldest = time.time() - days * 86400
    queued = start(
        f"channel:{channel}", client, channel, None,
        f"#{command.get('channel_name', channel)}: last {days} days",
        lambda progress: archive.fetch_channel(client, channel, oldest, progress),
        f"{command.get('channel_name', channel)}-{days}d-{stamp()}.zip",
    )
    if not queued:
        respond("An archive of this channel is already in progress.")


if __name__ == "__main__":
    SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"]).start()
