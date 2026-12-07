"""Offline tests: a fake Slack client stands in for the API. Run: python -m pytest -q"""
import io
import os
import zipfile
from unittest import mock

import slack_sdk

os.environ.setdefault("SLACK_BOT_TOKEN", "xoxb-test")
with mock.patch.object(slack_sdk.WebClient, "auth_test", return_value={
    "ok": True, "url": "https://x.slack.com/", "team": "T", "user": "packrat",
    "team_id": "T1", "user_id": "U0", "bot_id": "B1", "is_enterprise_install": False,
}):
    import app  # noqa: E402
import archive  # noqa: E402

ROOT = "1700000000.000100"
THREAD = [
    {"ts": ROOT, "thread_ts": ROOT, "user": "U1", "reply_count": 2,
     "text": "Decision: ship v2 on <https://example.com/plan|Friday>, cc <@U2> <!here>",
     "files": [{"id": "F1", "name": "spec.pdf", "size": 10, "url_private_download": "https://files/F1"},
               {"id": "F2", "name": "huge.mov", "size": 10**10, "url_private_download": "https://files/F2"}]},
    {"ts": "1700000100.000200", "thread_ts": ROOT, "user": "U2", "text": "agreed &amp; noted"},
    {"ts": "1700000200.000300", "thread_ts": ROOT, "bot_profile": {"name": "CI"}, "text": "build green"},
]


class FakeClient:
    def __init__(self):
        self.updates, self.uploads, self.posts = [], [], []

    def conversations_replies(self, channel, ts, limit=200, cursor=None):
        if limit == 1:
            return {"messages": [THREAD[0]]}
        # two pages to exercise pagination
        if cursor is None:
            return {"messages": THREAD[:2], "response_metadata": {"next_cursor": "p2"}}
        return {"messages": THREAD[2:], "response_metadata": {"next_cursor": ""}}

    def conversations_history(self, channel, oldest, limit=200, cursor=None):
        return {"messages": [THREAD[0], {"ts": "1600000000.0", "user": "U1", "text": "older"}]}

    def users_info(self, user):
        return {"user": {"name": user, "profile": {"display_name": {"U1": "ada", "U2": "grace"}[user]}}}

    def chat_postMessage(self, **kw):
        self.posts.append(kw)
        return {"ts": "9.9"}

    def chat_update(self, **kw):
        self.updates.append(kw["text"])

    def files_upload_v2(self, **kw):
        self.uploads.append(kw)


def read_zip(data):
    zf = zipfile.ZipFile(io.BytesIO(data))
    return zf, zf.read("transcript.md").decode()


def test_markdown_conversion():
    md = archive.slack_to_markdown(THREAD[0]["text"], lambda u: "grace")
    assert md == "Decision: ship v2 on [Friday](https://example.com/plan), cc @grace @here"


def test_fetch_thread_paginates():
    assert [m["ts"] for m in archive.fetch_thread(FakeClient(), "C1", ROOT)] == [m["ts"] for m in THREAD]


def test_channel_fetch_orders_and_expands_threads():
    msgs = archive.fetch_channel(FakeClient(), "C1", 0)
    assert [m["ts"] for m in msgs] == ["1600000000.0"] + [m["ts"] for m in THREAD]


def test_build_zip_saves_files_and_skips_oversized():
    res = archive.build_zip(THREAD, "t", archive.NameCache(FakeClient()), lambda url: b"PDF",
                            max_file_bytes=1000, max_total_bytes=10_000)
    zf, md = read_zip(res.zip_bytes)
    assert res.files_saved == 1 and len(res.files_skipped) == 1
    assert zf.read("attachments/F1_spec.pdf") == b"PDF"
    assert "**ada**" in md and "> **grace**" in md and "> agreed & noted" in md and "**CI**" in md
    assert "huge.mov _(not saved: too large" in md


def test_failed_download_does_not_sink_archive():
    def boom(url):
        raise RuntimeError("403")
    res = archive.build_zip(THREAD[:1], "t", lambda u: "x", boom, 1000, 10_000)
    assert res.files_saved == 0 and "spec.pdf: 403" in res.files_skipped


def test_job_end_to_end():
    client = FakeClient()
    with mock.patch.object(archive, "download", return_value=b"PDF"):
        app.run_job("k", client, "C1", ROOT, "Thread", lambda p: archive.fetch_thread(client, "C1", ROOT), "t.zip")
    assert client.posts[0]["thread_ts"] == ROOT
    up = client.uploads[0]
    assert up["filename"] == "t.zip" and up["thread_ts"] == ROOT
    assert "Packed 3 messages and 1 files" in up["initial_comment"]
    assert client.updates[-1] == "📦 Done ✅"


def test_reaction_dedupes_running_jobs():
    client = FakeClient()
    with mock.patch.object(app.workers, "submit") as submit:
        ev = {"reaction": "package", "item": {"type": "message", "channel": "C1", "ts": THREAD[1]["ts"]}}
        app.on_reaction(ev, client)
        app.on_reaction(ev, client)       # second reaction while first is running
        app.on_reaction({**ev, "reaction": "thumbsup"}, client)
    assert submit.call_count == 1
    assert submit.call_args.args[1] == f"thread:C1:{ROOT}"   # resolved reply -> thread root
    app.in_flight.clear()


def test_command_validates_days():
    acks = []
    app.on_command(acks.append, {"text": "9999", "channel_id": "C1"}, FakeClient(), print)
    assert "between 1 and 365" in acks[0]
