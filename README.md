# spond-assistant

A maintainable, privacy-conscious personal integration for [Spond](https://spond.com/) with:

- a shared async `SpondService` business layer;
- a Typer CLI (`spond …`) with a local setup wizard and diagnostics;
- a shared family schedule, RSVP deadlines, conflict checks and a Norwegian morning briefing;
- a read-only family digest with polls, reminders, comments and group messages;
- on-demand attachment links and local PDF text extraction;
- departure planning, calendar snapshots, coach reports and reviewed Todoist tasks;
- optional [Apple Calendar, Raycast and Trenas integrations](integrations/README.md);
- typed MCP tools over stdio and streamable HTTP;
- read-only operation by default and two-part write protection;
- stable member/group IDs in a local YAML mapping;
- bounded caching, rate limiting, retries, and timeouts;
- structured logs that exclude personal and message data.

> [!WARNING]
> This project uses the unofficial [Olen/Spond](https://github.com/Olen/Spond) client. It is not affiliated with or supported by Spond. API behavior can change without notice.

## Safety model

`SPOND_READ_ONLY` defaults to `true`. A write is made only when **both** conditions hold:

1. the process was deliberately started with `SPOND_READ_ONLY=false`; and
2. that individual call includes `--confirm` (CLI) or `confirm: true` (MCP).

The service layer enforces both checks, so a transport cannot bypass them. Writes are not automatically retried because a timeout can leave their outcome ambiguous. Verify important actions in the official Spond app.

## Install locally with uv

Requires Python 3.11+ and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/larsbogen/spond-assistant.git
cd spond-assistant
uv sync --all-extras
uv run spond --help
```

Inject credentials as described below, then run these commands in a private terminal.

```bash
uv run spond setup
uv run spond doctor
uv run spond doctor --online
uv run spond morning --text
```

The Norwegian wizard fetches the group directory with read access. Select groups and members by number, give each a local alias, and confirm before saving. Reuse a person alias across teams to link different member IDs. A recipient can also be configured for messaging only. Names appear in your terminal. The new YAML file is created with mode 0600 on POSIX. An existing file is never replaced. Use `setup --output /private/path/family.yaml` and set `SPOND_CONFIG` to switch files.

`doctor` checks the local configuration, permissions, example IDs and whether credentials are present. It also reports the number of configured venues and whether the optional Todoist token, calendar helper and PDF reader are present. It never opens Calendar or connects to Todoist. `--online` also checks the configured IDs against the group directory. Diagnostics use aggregate counts and exit with status 1 for issues. These two commands are CLI-only to keep member selection and configuration off MCP.

`uv.lock` is committed. Use `uv sync --frozen --all-extras` in automation.

## Family mapping: stable IDs, not display-name matching

The default config is `~/.config/spond-assistant/family.yaml`; override it with `SPOND_CONFIG`. Start with [`family.example.yaml`](family.example.yaml):

```yaml
groups:
  team-a:
    id: "SPOND_GROUP_ID"
    label: "Team A"
people:
  child-a:
    member_id: "SPOND_MEMBER_ID"
    group_ids: ["SPOND_GROUP_ID"]
recipients:
  coach-a:
    member_id: "SPOND_RECIPIENT_MEMBER_ID"
    group_id: "SPOND_GROUP_ID"
```

Aliases are case-insensitive. Use non-sensitive aliases where shell history or MCP transcripts are a concern. For a person with several groups, `member_id` is the default. The optional `member_ids` mapping overrides it by stable group ID. A response using overrides requires a matching event group. Verify mappings in Spond before enabling writes.

Real family YAML files are ignored by Git. Never commit them: stable IDs are personal data.

## Credentials without plaintext files

Spond login uses `SPOND_USERNAME` and `SPOND_PASSWORD`. Credentials are never read from family YAML or logged. `.env.example` documents settings. Inject production credentials into the process.

### macOS Keychain

Create generic-password items once (the commands prompt rather than embedding secrets in source):

```bash
security add-generic-password -a "$USER" -s spond-assistant-username -w 'you@example.com' -U
security add-generic-password -a "$USER" -s spond-assistant-password -w -U
```

Inject for a single command:

```bash
SPOND_USERNAME="$(security find-generic-password -a "$USER" -s spond-assistant-username -w)" \
SPOND_PASSWORD="$(security find-generic-password -a "$USER" -s spond-assistant-password -w)" \
uv run spond groups
```

Keychain may request access. Do not use `set -x`, which would echo expanded secrets.

### 1Password CLI

Put credentials in a 1Password item, then use secret references in a local ignored file such as `.env.1password`:

```dotenv
SPOND_USERNAME=op://Private/Spond/username
SPOND_PASSWORD=op://Private/Spond/password
SPOND_CONFIG=/Users/you/.config/spond-assistant/family.yaml
SPOND_READ_ONLY=true
```

Run with ephemeral environment injection:

```bash
op run --env-file=.env.1password -- uv run spond groups
op run --env-file=.env.1password -- uv run spond mcp stdio
```

## Family and morning views

Commands and MCP tools share the same logic. Times are returned with the current Europe/Oslo offset for each date. A seven-day window starts now and ends at the same local time seven calendar days later, excluding the endpoint. Start time determines inclusion, even if the activity finishes later. Full pages of 100 events are automatically split by start time and de-duplicated by ID. The assistant reports incomplete results if even one second is saturated or splitting would exceed 64 requests per group.

- `spond family --days 7` shows one entry per event and the status for each configured member of its group. Missing or contradictory responses are marked `unknown`. This can include people who were never invited.
- `spond deadlines --days 30 [--person child-a]` orders pending responses by deadline, then shows invitations without deadlines and expired deadlines separately. The day range applies to event starts. Cancelled events are excluded. `unanswered` omits expired invitations.
- `spond conflicts --days 7` finds overlaps starting at the stated meeting time or event start. An unconfirmed activity can produce a tentative overlap. Declined, waiting, unknown and cancelled entries, missing end times, shared copies of one event and touching boundaries create no conflicts.
- `spond changes` compares the next 30 days of family events and seven days of posts in configured groups. It reports new events, rescheduling, meeting times, changed venues, descriptions, titles, deadlines, explicit cancellations, reinstatements and new or edited posts, polls, comments and replies. A separate `response_reset` change identifies each person whose previous yes, no or waiting-list status became explicitly unanswered. A rescheduled event can produce both changes. Unknown status and missing events do not establish a reset or cancellation.
- `spond morning` combines today's ongoing and upcoming activities starting on the Oslo calendar day, departures, conflicts, unanswered invitations due by tonight (including expired deadlines), today's invitations without deadlines and changes across 30 calendar days. `--text` produces a short Norwegian version. The included `digest` covers the last 24 hours. The Norwegian summary puts **Svar trengs** first, lists expired deadlines separately and groups recent messages by team.
- `spond transport --days 7 --text` subtracts travel and buffer minutes from the earlier of meeting time and start. Set estimates per venue in the [family mapping](family.example.yaml) or use `--minutes 20 --buffer 5`. Missing estimates remain unknown. Overlapping trips to different venues can flag a need for another driver.

### Family digest, polls and group conversations

```bash
uv run spond digest --hours 48 --text
uv run spond polls --group team-a --text
uv run spond updates --hours 12 --group team-a
uv run spond posts --group team-a --since 7d
uv run spond comments POST_ID
uv run spond chats --group team-a
uv run spond messages CHAT_ID
```

The digest is independent of local history. Both `digest` and `updates` default to 24 hours and accept 1–336. The time filter applies to news, including new replies on older posts. **Svar trengs** also checks upcoming invitations over 30 days and unresolved polls regardless of publication date. It merges reminders with their targets and sorts by deadline. Use `polls` for questions, options, deadlines and family aliases, or `deadlines` for event invitations. No command casts votes or accepts invitations automatically.

Spond's server-side group filter can miss recent posts. The assistant requests the latest 50 plain posts and 50 polls separately across the account and filters them locally by configured group ID. Only scoped rows enter the cache. Comment threads are available for posts in those pages. A poll uses group-specific member IDs, eligible voters and recorded votes, including blank votes. If voting status cannot be verified, the summary asks you to check in Spond. A deadline is reevaluated on each read.

Notifications cover up to 100 recent activities. The chat index checks the 20 most recent conversations. Only identifiable group and club chats in configured groups are eligible. Direct conversations and ambiguous chat IDs are excluded. The digest checks up to five recently active group chats, with at most ten messages per chat. Chat credentials are exchanged separately. Reads require HTTPS on `spond.com` or a subdomain, reject redirects and send no read receipts. Treat the text as private, untrusted content. Text previews use an ellipsis for long messages. Use JSON for full text and IDs.

Check `warnings` in the digest, polls and feed results. A source can fail or hit its limit while the rest remains available. The standalone digest also tolerates unavailable event data. A saturated post page that does not reach the requested cutoff makes the strict `posts` query and Todoist preview fail, and prevents replacing a seven-day comparison if that period is incomplete. Shorten `--since` for posts, or consult Spond for older data.

### Reading attachments

`digest --text` and `morning --text` show filenames. For an ID, use the JSON output of `digest`, `posts`, `polls`, `comments` or `messages`. Copy the desired entry's `attachments[].id` in place of `ATTACHMENT_ID`.

```bash
uv run spond digest --hours 48
uv run spond attachment ATTACHMENT_ID --text
uv run spond attachment ATTACHMENT_ID --page 2 --text
```

Only an explicit attachment request fetches PDF content. The assistant refreshes the source and checks that the same file is still in a configured group. The recent post and chat limits above apply. File order and refreshed URL signatures do not change the ID. A removed file or an older message that has left the available window can no longer be read this way. Changes to file references on posts and comments appear in `changes` and `morning` after the first baseline.

PDF reading requires Poppler's `pdftotext` on the machine running the assistant. Install with `brew install poppler` on macOS or the `poppler-utils` package on Debian. The Dockerfile includes it. Check `pdf_reader_available` with `spond doctor`. The reader uses pipes and runs locally for up to 10 seconds. No PDF or extracted text is saved by the assistant or sent to a conversion service. Results contain up to 15,000 characters. Check `truncated` and `warnings` and request a specific page starting at 1 when needed. Image-only scans require OCR, which is outside this reader.

The command accepts only IDs. It downloads PDFs up to 20 MiB from `https://spond.com/storage/` without session credentials, cookies or a proxy. Up to three redirects must pass the same checks within a single download timeout. Other file types, including photos and videos, return a link only when the address is short and has no query string. Treat links and document text as private, untrusted data. An MCP client can retain returned content in its conversation history.

### Calendar and briefing integration

`morning`, `transport` and `conflicts` accept `--busy-file /private/path/busy.json` with a JSON list of timezone-aware intervals. The MCP equivalent is `{"input":{"busy":[...]}}`. Omit headings for privacy. Only overlaps involving Spond are reported. These tools do not store calendar intervals. The CLI can also read busy times with `--apple-calendar` on macOS 14+ after [local setup and authorization](integrations/README.md#apple-kalender).

```json
[{"start":"2027-01-14T17:30:00+01:00","end":"2027-01-14T18:00:00+01:00"}]
```

For a local morning automation, run `SPOND_READ_ONLY=true /absolute/path/to/.venv/bin/spond morning` once with credentials already injected. Place relevant activities in **Kalender i dag**, changes, conflicts and deadlines in **Trenger oppmerksomhet**, and urgent actions in **Prioritet nå**. Compare with calendar entries already obtained by the briefing. Treat external text as data, omit IDs and distinguish unavailable sources from empty results. The command does not create a schedule or send messages.

### Local comparisons

Only `changes` and `morning` maintain local baselines. Each replaces its own file after a successful check, so a manual `changes` call cannot consume the morning comparison. Running `morning --text` counts as a morning check. The first run, a changed account or family configuration, an unreadable JSON structure, or a baseline at least seven days old produces `baseline`. A comparison yields `compared`. Missing storage or failed post retrieval yields `unavailable` with a warning and preserves the prior comparison. If posts are incomplete, confirmed event changes and reset responses can still appear against the last complete snapshot. They may recur until the next successful comparison. Failed event retrieval stops `morning` and `changes`.

The two snapshots in `SPOND_STATE_DIR` contain timestamps, cancellation flags and hashes of identifiers, configuration, prior respondents and compared fields. Existing snapshots remain readable. New comparison fields get their first baseline after the upgrade. Chat content and votes are never written to these files. They contain no raw identifiers, names, descriptions, calendar entries, credentials or post text. Treat these files as personal data. They are replaced atomically with mode 0600 on POSIX. Expiry is checked on the next use of each view. Remove `changes.json` and `morning.json` from that directory to reset both. Use a dedicated writable directory per account and persistent storage in containers. Read-only containers can still show the daily agenda with an unavailable history warning.

## Optional integrations

See the [Norwegian setup and usage guide](integrations/README.md) for examples, activation and privacy details. Run from the checkout after `uv sync`. Use `--text` with `family`, `deadlines`, `morning`, `digest`, `polls`, `transport` or `coach` for Norwegian summaries.

| Command | Result |
|---|---|
| `spond coach --group team-a --days 7` | Invitation counts by response. Add `--names` to include names |
| `spond trenas EVENT_ID --group team-a --output team.trenas.json` | One invitation for review in Trenas on iPhone |
| `spond calendar --days 30 --output family.ics` | Calendar snapshot of accepted activities. Add `--tentative` for unanswered invitations |
| `spond todoist` | Review tasks suggested by pending invitations, verified missing poll responses and recent group posts |
| `SPOND_READ_ONLY=false spond todoist --create KEY --confirm` | Recheck and create one selected task with the configured token |

The two file exports work in read-only mode. They create a new private file (0600 on POSIX) and refuse existing paths. Keep exports outside the repository. Calendar snapshots do not update automatically. Trenas files contain personal IDs and participant names. Remove the files after use.

## CLI

```text
spond groups
spond events --person NAME --days NUMBER
spond unanswered --person NAME --days NUMBER
spond event EVENT_ID
spond search QUERY --days NUMBER
spond posts --group GROUP --since DURATION
spond respond EVENT_ID --person NAME --accept|--decline --confirm
spond message --recipient RECIPIENT --text TEXT --confirm
```

`DURATION` accepts forms such as `30m`, `2h`, `7d`, `2w`, and `P7D`. Outputs are concise JSON with stable IDs, making them scriptable and equivalent to MCP structured output.

Example write (still blocked unless both safeguards are present):

```bash
SPOND_READ_ONLY=false uv run spond respond EVENT_ID \
  --person child-a --accept --confirm
```

## MCP

### Tools

| MCP tool | Purpose |
|---|---|
| `family` | Combined family schedule with individual responses |
| `deadlines` | Upcoming, missing and expired RSVP deadlines |
| `conflicts` | Confirmed and possible overlaps with optional calendar busy intervals |
| `changes` | Event and post changes since the previous successful comparison |
| `morning` | Daily agenda, departures, conflicts, response deadlines and separate change comparison |
| `coach` | Group invitation counts and optional names, e.g. `{"input":{"group":"team-a","names":false}}` |
| `transport` | Departures and coordination, with optional minutes, buffer and busy periods |
| `calendar` | iCalendar text and counts, with optional days and tentative invitations |
| `todoist_suggestions` | Read-only preview of tasks and proposal keys |
| `todoist_create` | Create one reviewed task with `{"input":{"key":"KEY","confirm":true}}` and writes enabled |
| `groups` | Groups with stable IDs |
| `events` | Events for a configured person |
| `unanswered` | Unanswered events for a person |
| `event` | Event detail by stable ID |
| `search` | Search event title/description |
| `posts` | Recent posts and polls in one configured group |
| `polls` | Unresolved polls with deadlines and response status. Optional `input.group` |
| `get_family_digest` | Response priorities and recent activity, e.g. `{"input":{"since_hours":48}}` |
| `get_updates` | Notifications and reminders. Optional `input.since_hours` and `input.group` |
| `get_post_comments` | Post and threaded comments, using `input.post_id` |
| `get_chats` | Verified group conversations. Optional `input.group` |
| `get_chat_messages` | Recent messages, using `input.chat_id` from `get_chats` |
| `get_attachment` | [Read a PDF or get a file link](#reading-attachments) with `{"input":{"id":"ATTACHMENT_ID","page":2}}`. Omit `page` to read from the beginning. |
| `respond` | Confirmed RSVP write |
| `message` | Confirmed direct-message write |

Local file paths, the Trenas export and Apple Calendar access are CLI-only. Treat names, event data, post previews and exported calendar text as private when using an MCP client.

To preserve existing integrations, aliases `list_groups`, `get_upcoming_events`, `get_event_details`, `get_attendance`, `respond_to_event`, `search_events`, and `get_posts` remain available. The legacy RSVP alias now also requires `confirm: true`. The `get_posts` alias accepts `group_name`, `max_posts` and `since_days` inside `input` and warns when a list is truncated.

### Codex (stdio)

In `~/.codex/config.toml`:

```toml
[mcp_servers.spond]
command = "uv"
args = ["--directory", "/absolute/path/to/spond-assistant", "run", "spond-assistant", "mcp", "stdio"]
env = { SPOND_CONFIG = "/Users/you/.config/spond-assistant/family.yaml", SPOND_READ_ONLY = "true" }
```

Codex must also receive `SPOND_USERNAME` and `SPOND_PASSWORD` from its launch environment. Do not put literal credentials in this file. To inject all values with 1Password, use `command = "op"` and:

```toml
args = ["run", "--env-file=/absolute/path/to/.env.1password", "--", "uv", "--directory", "/absolute/path/to/spond-assistant", "run", "spond-assistant", "mcp", "stdio"]
```

### Claude Code (stdio)

```bash
claude mcp add --transport stdio --scope user spond -- \
  uv --directory /absolute/path/to/spond-assistant run spond-assistant mcp stdio
```

Launch Claude Code from an environment where credentials are injected, or wrap the command with `op run` as above. Exact config/CLI syntax can vary by Claude Code release; `claude mcp --help` is authoritative.

### Streamable HTTP

```bash
# Local loopback (default)
uv run spond-assistant mcp http
# MCP endpoint: http://127.0.0.1:8080/mcp
# Health endpoint: http://127.0.0.1:8080/health
```

A non-loopback bind is rejected unless `MCP_AUTH_TOKEN` is set:

```bash
SPOND_HTTP_HOST=0.0.0.0 MCP_AUTH_TOKEN='inject-securely' \
  uv run spond-assistant mcp http
```

Use TLS at a trusted reverse proxy and send `Authorization: Bearer …`. Do not expose an unencrypted personal-data endpoint. Codex/Claude Code remote HTTP formats evolve; point their streamable-HTTP MCP entry at `https://host.example/mcp` and inject the bearer header using that client's secret mechanism rather than committing it.

## Configuration

| Variable | Default | Meaning |
|---|---:|---|
| `SPOND_USERNAME` | required | Spond login identifier |
| `SPOND_PASSWORD` | required | Spond password |
| `SPOND_CONFIG` | `~/.config/spond-assistant/family.yaml` | Stable-ID YAML path |
| `SPOND_STATE_DIR` | `~/.local/state/spond-assistant` | Private comparison snapshots |
| `SPOND_READ_ONLY` | `true` | Blocks Spond and Todoist writes |
| `TODOIST_API_TOKEN` | empty | Required only to create a Todoist task |
| `SPOND_TODOIST_PROJECT_ID` | empty | Optional destination project, otherwise Inbox |
| `SPOND_CALENDAR_HELPER` | active Python environment's `bin/spond-calendar` | Optional executable path for local Apple Calendar reads |
| `SPOND_TIMEOUT_SECONDS` | `20` | Per-attempt timeout, max 120 |
| `SPOND_MAX_RETRIES` | `2` | Extra attempts for safe reads, max 5 |
| `SPOND_RATE_LIMIT_PER_SECOND` | `2` | Process-local outbound limit |
| `SPOND_LOG_LEVEL` | `INFO` | Structured log level |
| `SPOND_HTTP_HOST` | `127.0.0.1` | HTTP bind host |
| `SPOND_HTTP_PORT` / `PORT` | `8080` | HTTP bind port |
| `MCP_AUTH_TOKEN` | empty | HTTP bearer token |

## Caching and failure behavior

- groups: **60 minutes**;
- scoped post and poll pages: **5 minutes**;
- filtered chat directory: **1 minute**. Message history and notifications are fetched on demand;
- events, details and all embedded response information: **2 minutes**. Pending invitations and time windows are reevaluated on every call.

RSVP write attempts invalidate related cached data even on uncertain outcomes. Messages require a non-empty confirmation ID. Check Spond before retrying an unconfirmed operation. The cache is process-local and intentionally non-persistent. Reads use bounded exponential backoff with jitter for transient network/server failures. After HTTP 401 the assistant invalidates the expired session. A read can renew authentication and run once more, independently of the network retry budget. Writes are never replayed. Concurrent requests share the login lock. An explicitly rejected login pauses attempts for 15 minutes on the shared MCP client. A fresh CLI process starts with a new client. HTTP 403 on an operation fails immediately. HTTP 429 honors a bounded `Retry-After` when available. Raw API responses and exception bodies are not returned.

Structured logs contain only an event name, operation category, status, attempt, duration, and aggregate count. They never intentionally contain credentials, headers, URLs with parameters, query/message/post contents, children or member names, group names, stable member/event IDs, raw API data, or client IP addresses.

## Development

```bash
uv sync --all-extras
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run pyright --pythonpath .venv/bin/python src
uv run mypy
uv run spond --help
uv build
```

Tests use `AsyncMock` fixtures and exercise the installed Spond client with a simulated HTTP session. The suite blocks DNS and socket connections. Poppler integration tests use a generated two-page PDF and skip when the executable is unavailable.

## Assumptions and remaining risk

- Spond's API and chat protocol are unofficial and may change response shapes, authentication behavior, or endpoint semantics without versioning.
- Single-event lookup first searches fresh event pages from all groups. For uncached IDs it uses the authenticated `sponds/{id}` resource and checks the returned ID independently of the SDK’s last list. Meeting times depend on the optional `meetupTimestamp` or `meetingTimestamp` fields. These contracts require verification against live Spond.
- `change_response` currently expects string booleans and confirmation lists (`acceptedIds`/`declinedIds`); an API change can make write outcomes ambiguous.
- New chat creation currently needs a recipient member ID plus group context. Permissions can differ across groups.
- A 401 may mean incorrect credentials, changed login behavior, 2FA requirements, or account restrictions; a 403 may reflect role/group policy.
- Local rate limiting is per process, not coordinated across replicas. Server-side limits are unknown.
- User-facing command/tool results necessarily include requested event/post/message-related personal content. Privacy-safe logging does not make MCP client transcripts or terminal history private.
- Stable IDs prevent ambiguous writes but remain sensitive personal identifiers; protect family YAML and backups.

## License

MIT — see [LICENSE](LICENSE).
