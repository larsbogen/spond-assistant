# spond-assistant

A maintainable, privacy-conscious personal integration for [Spond](https://spond.com/) with:

- a shared async `SpondService` business layer;
- a Typer CLI (`spond …`);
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
git clone https://github.com/YOUR_GITHUB_USER/spond-assistant.git
cd spond-assistant
uv sync --all-extras
mkdir -p ~/.config/spond-assistant
cp family.example.yaml ~/.config/spond-assistant/family.yaml
$EDITOR ~/.config/spond-assistant/family.yaml
```

Run without activating the virtual environment:

```bash
SPOND_USERNAME='you@example.com' SPOND_PASSWORD='…' uv run spond groups
uv run spond --help
uv run spond mcp stdio
```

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

Aliases are case-insensitive local labels. Use non-sensitive aliases where shell history or MCP transcripts are a concern. Group/member IDs can initially be obtained from the output of `spond groups` and Spond API inspection. The unofficial API does not expose a supported ID-discovery contract, so verify mappings carefully in the official app before enabling writes.

Real family YAML files are ignored by Git. Never commit them: stable IDs are personal data.

## Credentials without plaintext files

The application reads only `SPOND_USERNAME` and `SPOND_PASSWORD`; it never reads credentials from family YAML and never logs them. `.env.example` documents settings, but production credentials should be injected into the process.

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
| `groups` | Groups with stable IDs |
| `events` | Events for a configured person |
| `unanswered` | Unanswered events for a person |
| `event` | Event detail by stable ID |
| `search` | Search event title/description |
| `posts` | Recent group-wall posts |
| `respond` | Confirmed RSVP write |
| `message` | Confirmed direct-message write |

To preserve existing integrations, aliases `list_groups`, `get_upcoming_events`, `get_event_details`, `get_attendance`, `respond_to_event`, `search_events`, and `get_posts` remain available. The legacy RSVP alias now also requires `confirm: true`.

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
| `SPOND_READ_ONLY` | `true` | Blocks all writes |
| `SPOND_TIMEOUT_SECONDS` | `20` | Per-attempt timeout, max 120 |
| `SPOND_MAX_RETRIES` | `2` | Extra attempts for safe reads, max 5 |
| `SPOND_RATE_LIMIT_PER_SECOND` | `2` | Process-local outbound limit |
| `SPOND_LOG_LEVEL` | `INFO` | Structured log level |
| `SPOND_HTTP_HOST` | `127.0.0.1` | HTTP bind host |
| `SPOND_HTTP_PORT` / `PORT` | `8080` | HTTP bind port |
| `MCP_AUTH_TOKEN` | empty | HTTP bearer token |

## Caching and failure behavior

- groups: **60 minutes**;
- events, event details, and posts: **5 minutes**;
- attendance/unanswered status: **2 minutes**.

RSVP writes invalidate event and attendance caches. The cache is process-local and intentionally non-persistent. Reads use bounded exponential backoff with jitter for transient network/server failures. HTTP 401 and 403 fail immediately with safe messages. HTTP 429 honors a bounded `Retry-After` and then fails safely. Raw API responses and exception bodies are not returned.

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

Tests use `AsyncMock` fixtures and globally block DNS/socket connections. They must never contact Spond.

## Assumptions and remaining risk

- Spond's API and chat protocol are unofficial and may change response shapes, authentication behavior, or endpoint semantics without versioning.
- `change_response` currently expects string booleans and confirmation lists (`acceptedIds`/`declinedIds`); an API change can make write outcomes ambiguous.
- New chat creation currently needs a recipient member ID plus group context. Permissions can differ across groups.
- A 401 may mean incorrect credentials, changed login behavior, 2FA requirements, or account restrictions; a 403 may reflect role/group policy.
- Local rate limiting is per process, not coordinated across replicas. Server-side limits are unknown.
- User-facing command/tool results necessarily include requested event/post/message-related personal content. Privacy-safe logging does not make MCP client transcripts or terminal history private.
- Stable IDs prevent ambiguous writes but remain sensitive personal identifiers; protect family YAML and backups.

## License

MIT — see [LICENSE](LICENSE).
