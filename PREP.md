# Packrat: interview prep (gitignored, stays on your machine)

> **Do this first:** install it in a real workspace (README → Setup), archive a real
> thread with a file in it, and open the zip. Then everything below is first-hand.

## The written answer

**Have you built a Slack app or bot? What did it do, and how did it handle files or long-running tasks?**

Yes. I built Packrat, a Python Slack bot (Bolt, Socket Mode) that archives
conversations before Slack's free plan hides them after 90 days. React to any
message with 📦 and it replies in the thread with a zip: a Markdown transcript of
the whole thread plus every attached file. `/packrat 90` does the same for a
channel's last 90 days, threads included.

Long-running tasks: Slack needs an ack within 3 seconds or it retries, and a big
channel can take minutes. So handlers only validate input and ack, then hand the job
to a thread pool. The job posts one status message and edits it as it goes
(throttled to every 2 s). It retries on HTTP 429 using `Retry-After`, and skips
duplicate jobs when two people trigger the same thread.

Files: it downloads attachments from `url_private_download` with the bot token. It
detects the HTML login page Slack returns when the `files:read` scope is missing,
and it enforces per-file and per-archive size caps. Any file it can't save is listed
in the reply instead of failing the job. The zip is uploaded with `files_upload_v2`.

## 30-second spoken version

"Slack's free plan hides history after 90 days, so I made a bot that lets anyone
save a thread by reacting with a package emoji. It sends back a zip with a Markdown
transcript and all the files. The interesting part was the 3-second ack rule: I ack
right away, do the work in a background pool, and keep the user posted by editing
one progress message."

## Likely follow-up questions

**Why Socket Mode instead of HTTP events?**
No public URL, ngrok, or request-signature checks needed, so it runs on a laptop
behind a firewall. For production at scale I'd switch to HTTP behind a load balancer.

**What happens if you don't ack in 3 seconds?**
Slack shows the user an error for slash commands, and it retries events up to 3
times. Without a fast ack you'd get duplicate archives. That's also why there's an
`in_flight` set keyed by channel + thread.

**Why a thread pool and not asyncio or a queue?**
It's the simplest thing that works for one process. The weakness: jobs live in
memory, so a restart loses them. Next step would be a real queue (Redis + RQ/Celery,
or SQS) with workers, so jobs survive restarts and scale out.

**How does pagination work?**
`conversations.history` and `conversations.replies` return up to 200 messages plus a
`next_cursor`. I loop until the cursor is empty. History only returns top-level
messages, so for each message with `reply_count > 0` I fetch its replies too.

**Rate limits?**
History and replies are Tier 3 (about 50 requests/min). The SDK's
`RateLimitErrorRetryHandler` sleeps for `Retry-After` and retries, up to 5 times.
Worth knowing: since 2025, Slack limits these two methods to 1 request/min and 15
messages per page for *commercially distributed* apps that aren't in the Marketplace.
Packrat is an internal app installed in your own workspace, so it keeps the normal limits.

**How does the reaction find the thread if someone reacts to a reply?**
`conversations.replies` with the reply's ts returns the message, and its
`thread_ts` is the thread root (`find_thread_root` in archive.py).

**Why download files at all, not just link them?**
On the free plan the files disappear too, so links would die. Downloading needs
`Authorization: Bearer <bot token>`; without the `files:read` scope Slack returns an
HTML login page with status 200, which is why I check the content type.

**Memory concerns?**
The zip is built in memory, bounded by `PACKRAT_MAX_TOTAL_MB` (default 200). To
remove the cap I'd stream to a temp file on disk and upload from there.

**Why `files_upload_v2`?**
The old `files.upload` is deprecated. v2 gets an upload URL, sends the bytes there,
then completes the upload, sharing it into the channel/thread.

**Security?**
Tokens live in `.env` (gitignored). The bot can only read channels it's in.
Private channels need an explicit `/invite`; it only auto-joins public channels.
The archive is posted into the same channel, so it never shows content to anyone
who couldn't already see it.

**How did you test it?**
`archive.py` has no Slack/Bolt dependency, so I tested it with a fake client:
pagination, Markdown conversion, oversized and failed downloads, dedupe, and an
end-to-end job run. Plus manual testing in a real workspace.

**What would you add next?**
Scheduled automatic archives (e.g. weekly), exporting straight to Google Drive/S3,
and a persistent job queue.

## Code map (know where each thing is)

- `app.py` `on_reaction` / `on_command`: validate, ack, `start()` the job
- `app.py` `start()`: dedupe via `in_flight` set + lock, submit to `workers`
- `app.py` `run_job()`: fetch → `build_zip` → `files_upload_v2`, errors shown in the progress message
- `app.py` `Progress`: one message, `chat_update` throttled to 2 s
- `archive.py` `fetch_thread` / `fetch_channel`: cursor pagination
- `archive.py` `slack_to_markdown`: `<@U123>` → @name, `<url|text>` → `[text](url)`
- `archive.py` `build_zip`: transcript + attachments, size caps, skip list
