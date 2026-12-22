# Contributing

[繁體中文](CONTRIBUTION.md) | English

See [ARCHITECTURE.md](ARCHITECTURE.md) for architecture and dependency boundaries,
and [Makefile](Makefile) or `make help` for common commands.
Read the relevant source and tests before making changes.

## Environment setup

Use Python 3.11 and `uv`:

```bash
make setup
cp .env.example .env
```

Configure the services you need in [`.env.example`](.env.example):

- The Agent requires `GOOGLE_API_KEY`.
- Member and event data require `NTUAI_MCP_URL`, `NTUAI_MCP_API_KEY`, and appropriate
  read/write permissions.
- `MCP_SERVER_URL` connects the Agent to **local Ian tools**, defaulting to
  `http://localhost:5191/mcp`. It is not the remote `NTUAI_MCP_URL`.
- Set the same dedicated `MCP_AUTH_SECRET` on the Agent and Ian MCP server
  (generate with `openssl rand -hex 32`). Both require at least 32 bytes and reject
  missing/short secrets. Never reuse `NTUAI_MCP_API_KEY`. Use HTTPS across hosts.
  Deploy both components together: caller identity is no longer a tool argument.
- Configure Discord, Facebook, LINE, and ngrok only as needed.

The locked `discord` distribution (2.3.2) provides `discord.py` (2.7.1), whose
`discord/player.py` imports `audioop`. That import emits a deprecation warning on
Python 3.11. Upstream `discord.py` declares `audioop-lts` for Python 3.13 and
newer, providing an import compatibility path after `audioop` was removed from
the standard library; it does not silence the Python 3.11 warning (see the
[upstream issue](https://github.com/Rapptz/discord.py/issues/9477)). Keep the
Python version ceiling unchanged until the target runtime is validated, and
check Discord startup and tests when upgrading it.

Do not commit `.env`, credentials, or real user data.

## Local chat

No Discord or webhook process is needed. Run these in separate terminals:

```bash
uv run ian mcp --host 127.0.0.1 --port 5191
```

```bash
uv run ian chat
# Or use the member test identity
uv run ian chat --identity member --timeout 120
```

FAQ requires initialized RAG; event queries require Events read access.
Update `MCP_SERVER_URL` if you change the MCP port.

The CLI uses dedicated Discord test identifiers without connecting to Discord:

| Identity | `discord_acc_id` | Required data |
|----------|------------------|---------------|
| `visitor` (default) | `ian-test-visitor` | Must not belong to a User |
| `member` | `ian-test-member` | Active membership, no staff role |
| `staff` | `ian-test-staff` | Bound User with `admin` or `check-in-staff` role |

Roles and preferences are fetched before each question; failed lookups or invalid
identities produce errors. Do not substitute someone else's account IDs.

- `/identity visitor|member|staff`: switch identities and clear the conversation.
- `/clear`: clear the conversation without resetting daily usage.
- `/exit`, Ctrl+D, or Ctrl+C: exit and clean up the Agent.
- `--timeout`: seconds allowed for each lookup or Agent call; a timeout exits the CLI.

**This is not a sandbox or dry run.** Binding, subscription, preference updates,
and notifications have real side effects. The model may invoke staff notifications
on its own; `subscribe=null` does not prevent these notifications.
Use a test environment for writes and notifications, and read-only checks in production.
The CLI does not write production chat history, and Agent logs stay local;
neither isolates tool side effects.

## Running services

```bash
uv run ian --help
uv run ian serve              # MCP, webhook, reminder, Discord
```

You can also run `ian mcp`, `ian webhook`, `ian reminder --daemon`, or `ian discord`
separately through `uv run`. Press Ctrl+C once to stop Discord and clean up the Agent.

Docker Compose uses a CPU image and includes ngrok:

```bash
make docker-build
make docker-up
make docker-logs
make docker-down
```

See [architecture](ARCHITECTURE.md#執行與觀測) for liveness versus readiness.
For a metrics backend, enable OTLP using [`.env.example`](.env.example) and run
`docker compose --profile observability up -d` to start Collector, Prometheus, and Grafana.

## Changes and verification

- Preserve the [dependency direction](ARCHITECTURE.md#程式分層) and existing naming,
  helpers, and test style.
- Keep changes focused; do not overwrite or revert others' uncommitted changes.
- Add tests for behavior changes; prefer mocks for external MCP, LLM, and platform APIs.
- Prefer parametrized tests for the same flow with different inputs. When merging cases,
  preserve behavioral assertions and compare line and branch coverage before and after
  with `uv run pytest --cov-branch`.
- Update [`.env.example`](.env.example) for configuration changes and relevant docs
  for workflow changes.
- Keep credentials, personal data, and real platform account IDs out of logs,
  fixtures, documentation, and PRs.

Before submitting:

```bash
make test
make precommit
```

Platform, Docker, RAG, and startup changes also need relevant verification steps.
Agent generation completing does not confirm delivery; check gateway logs.

## Submitting a PR

1. Branch from the latest `main`, preferably with a `fix/`, `feat/`, or `docs/` prefix.
2. Open bugs and feature requests using an [issue template](.github/ISSUE_TEMPLATE/).
3. Use the [PR template](.github/PULL_REQUEST_TEMPLATE.md), link the issue, and list
   the impact, actual validation commands and results, and reasons and risks for skipped checks.
4. Match issue title prefixes, such as `[Bug]: ...`, `[Feature]: ...`, or `[Docs]: ...`.
