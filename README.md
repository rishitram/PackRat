# 📦 Packrat

On Slack's free plan, messages and files older than 90 days get hidden. Packrat
lets anyone save a conversation before that happens, with no admin export needed.

- **React with :package:** on any message, and Packrat replies in that thread with
  a `.zip` holding the whole thread as Markdown plus every attached file.
- **`/packrat 90`** archives the channel's last 90 days (threads included) the same way.

The zip contains `transcript.md` (names resolved, links readable, replies quoted
under their parent) and an `attachments/` folder that the transcript links into.

## Setup (about 5 minutes)

1. Go to https://api.slack.com/apps → **Create New App → From a manifest**, pick your
   workspace and paste `manifest.yml`.
2. **Basic Information → App-Level Tokens**: create one with the `connections:write`
   scope. That's your `SLACK_APP_TOKEN` (`xapp-…`).
3. **Install App** to the workspace and copy the Bot User OAuth Token (`xoxb-…`).
4. Run it:

   ```powershell
   cd packrat
   python -m venv .venv; .venv\Scripts\activate
   pip install -r requirements.txt
   copy .env.example .env   # then fill in both tokens
   python app.py
   ```

5. `/invite @Packrat` in a channel and react to something with :package:.

It uses Socket Mode, so it runs on a laptop with no public URL or ngrok.

## How it handles long jobs and files

- **The 3-second rule.** Slack retries any event or command not acknowledged within
  3 seconds. Handlers only validate input and `ack()`; the work goes to a
  thread pool.
- **Visible progress.** Each job posts one status message and edits it as it goes
  (`312 messages so far…`), throttled to one edit every 2 seconds.
- **Rate limits.** Large channels mean hundreds of paginated calls, so the client
  has a `RateLimitErrorRetryHandler` that honors `Retry-After` on HTTP 429.
- **No duplicates.** Two people reacting to the same thread at once gives one job,
  not two.
- **Files.** Attachments are downloaded from `url_private_download` with the bot
  token (the app checks for Slack's HTML login page, which is what a missing
  `files:read` scope returns). A per-file and a per-archive size cap keep memory in
  check, and anything skipped is listed in the reply instead of failing the job.
  The zip is built in memory and sent with `files_upload_v2`.

## Limits

- Private channels need an `/invite`; public ones are joined automatically for `/packrat`.
- Jobs live in memory: if the process restarts mid-job, that job is lost. For a
  multi-instance deploy, move jobs to a real queue (Redis/RQ, SQS) and stream large
  archives to disk.
- Packrat can only see what the free plan still shows. Run it before the 90 days are up.

## Tests

The tests run offline against a fake Slack client, so no tokens are needed:

```powershell
pip install -r requirements-dev.txt
python -m pytest -q
```

## Project layout

| File | What it is |
|---|---|
| `app.py` | Slack wiring: the reaction and slash-command handlers, background workers, progress messages |
| `archive.py` | Pure logic: paginated fetching, Slack-to-Markdown conversion, file downloads, zip building |
| `manifest.yml` | Paste into api.slack.com to create the app with the right scopes and events |
| `test_packrat.py` | Offline tests |
