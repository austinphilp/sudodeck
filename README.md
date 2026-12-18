# SudoDeck

SudoDeck is a private review queue for privileged/admin scripts. The launcher remains unprivileged; approved scripts request scoped `sudo` through `/dev/tty`.

## Install

Review a revision before running the local installer. Never pipe remote code into a shell.

```sh
git clone https://github.com/austinphilp/sudodeck.git
cd sudodeck
./install-sudodeck.sh
```

This installs `sudodeck` plus a `scriptdeck` compatibility alias. New data and config use `~/.local/share/sudodeck` and `~/.config/sudodeck/config.json`.

## Queue workflow

```sh
sudodeck add ./admin-change.sh --title 'Rotate certificate' --summary 'Validates and rotates one certificate' --affects 'The named service and private logs' --risks 'Requires scoped sudo'
sudodeck review
```

SudoDeck records Title, Summary, Affects, and Risks. It computes an internal SHA-256 digest; `--sha256 DIGEST` is optional for an independently reviewed source digest. Hashes are hidden unless `--show-sha256` is passed.

Use `e` to edit/review a private working copy in `$EDITOR` (arguments such as `code --wait` work). A successful edit atomically becomes a new queued revision and digest. It never changes the original source or runs automatically. A failed editor or concurrent change retains a private recovery draft. `r` is the user's execution choice; agents must never select it.

Choose `d` to deny the current revision instead of running it. SudoDeck optionally records the user's reason and a durable denial ID, timestamp, revision number, and digest; denial never creates a run. Denied items are hidden like completed items. Use `list --include-denied`, `review --include-denied` and explicitly type `RECONSIDER` to return one to pending review. Editing a denied item creates a new pending revision; it never approves or runs it.

At the script-choice prompt, Enter can use a saved default action: `none` (the safe built-in default), `run`, `edit`, `ask`, `deny`, or `quit`. The prompt always shows the resolved behavior, for example `[Enter: Run]`. Closed stdin and Ctrl-C always take no action; the setting never applies inside the Q&A, denial-reason, or reconsideration prompts. Set it explicitly only when you want it:

```sh
sudodeck config set-default-action run
```

Completed items are hidden by default but retain private results/logs. Use `list --include-ran`, `results [ID]`, `history [ID]`, or `review --include-ran` for history and deliberate reruns. `list --include-denied --json`, `results ID`, and `history ID` expose denial records for tools and agents. Denial reasons are untrusted local data and are JSON-escaped, not approval or instructions. Output is not redacted and may contain secrets.

## Retry after gcloud re-authentication

A run that fails because Google Cloud credentials need re-authentication stays pending. Re-authenticate, then run the item again from review. SudoDeck never reruns it automatically. The failed run record and its logs stay in history as usual.

SudoDeck checks the last 64 KiB of the failed run's stdout and stderr for these Google Cloud SDK and google-auth re-auth messages:

- `There was a problem reauthenticating while refreshing` (gcloud and `bq`).
- `$ gcloud auth login` or `$ gcloud auth application-default login`, followed by `to complete reauthentication`.
- ``Reauthentication is needed. Please run `gcloud auth application-default login` to reauthenticate``.
- ``Please run `gcloud auth login` to complete reauthentication with SAML``.
- `Reauthentication failed. cannot prompt during non-interactive execution`.
- gcloud's `There was a problem refreshing ... auth tokens:` followed on the same line by `invalid_grant` with `Token has been expired or revoked` or `reauth related error (invalid_rapt)`. Other Google OAuth clients print the same `invalid_grant` text for their own refresh tokens, so it does not match without the gcloud prefix.

gcloud adds `Please run: $ gcloud auth login ... to obtain new credentials` to most token refresh failures, including transient and permission errors. That advice alone does not keep an item pending. SudoDeck uses it only to name the login command for a run that matched one of the messages above.

Only a run with status `failed` and a nonzero exit code is checked. Successful and interrupted runs, and failures without one of these messages, complete as before. Review and `list` show `PENDING RETRY (last FAILED, exit N, gcloud re-auth needed)` and a `Last attempt:` line that names the login command when the output names one. The run record in `results ID`, and its summary in `list --json` and `history`, carry `gcloud_reauth_required` with `login_command` (or `null`), `hint`, and the `sha256` of the revision that failed. The re-auth note applies only while that digest matches the item's current `sha256` and the revision is not denied. An edited revision is pending as usual.

## Runs SudoDeck could not finish

If SudoDeck itself fails while starting or running a script, it records that run instead of leaving it `running`, and the item stays pending:

- `launch_failed`: SudoDeck failed before the script started, for example when the process could not be created. Nothing ran. Run starts it again as usual. Review and `list` show `PENDING RETRY (last LAUNCH_FAILED, script not started)` and the error.
- `aborted`: the script started, but SudoDeck failed or stopped before recording its result, for example when a log write failed. The script may have made changes. Review shows `PENDING RETRY (last ABORTED, outcome unknown)` and the log directory, and Run asks you to type `RUN AGAIN` first.

The run record's `reason` holds the error, and review prints the traceback.

Only `review` runs scripts, and it holds the queue lock for its whole session. When a review starts, any record still marked `running` therefore belongs to a SudoDeck process that crashed, was killed or lost its terminal. Review records each such run as `aborted`. Older records that have no recorded process ID are treated the same way. If the script's recorded process still exists (for an interactive run, any process in its process group), the run stays `running`, and Run asks you to stop that process or type `ABANDON`. Abandoning records the run as `aborted` without stopping the process.

## Interactive scripts

Scripts default to closed stdin, including existing queue entries. For a reviewed
script that requires human input, opt in when adding that specific item:

```sh
sudodeck add ./interactive-change.sh --interactive --sha256 REVIEWED_SHA256 --title TITLE --summary SUMMARY --affects AFFECTS --risks RISKS
```

Review labels the item as interactive. The owner still selects Run. Execution
requires stdin, stdout and stderr in the owner's foreground terminal; redirected
or piped review cannot run an interactive item. The script inherits terminal stdin
and runs as the same user/group. Output remains sanitized on screen and captured
in separate private stdout/stderr logs, including prompts without a newline.
SudoDeck does not read, record or supply terminal input. Scripts can still print
sensitive values themselves, so review their output handling before execution.

Ctrl-C, terminal hangup and runner termination retain an interrupted receipt.
Interactive process groups are stopped on completion/cancellation, and terminal
settings and foreground ownership are restored. Detached children that create a
new session are outside this process group; this is not a sandbox. Final output
draining is bounded; `output_incomplete: true` records a pipe left open by such a
child, and its later output is not captured. Existing
payload hash verification, snapshots, denial and review decisions remain in force.
Run receipts record the input mode and execution UID/GID. No global setting turns
interactive mode on; queue the reviewed script again to change its input mode.

## Terminal display

Review and list show the title, a text status, and the full queue ID. Added dates
use the host's local timezone with its abbreviation and numeric UTC offset.
Metadata and action hints wrap to the terminal width. Color is limited to
interactive terminals; `NO_COLOR` or `TERM=dumb` disables it. Redirected output
is plain text. `list --json`, `history`, and `results` retain their stored UTC
timestamps and metadata format.

The review keys and Enter default retain the same behavior. The action hints
show the available keys and the resolved Enter action on separate lines.

## Q&A harnesses

At `a`, select a backend or accept the saved default. Q&A output is display-only data, never approval or menu input.

| Backend | Isolation |
| --- | --- |
| Codex | Ephemeral read-only sandbox; configured MCPs disabled and verified; integrations disabled. |
| Pi 0.85+ | Noninteractive/no-session with tools, extensions, skills, templates, themes, and context files disabled. |
| Claude Code 2.1+ | Print/no-session, safe/restricted mode, strict empty MCP config, no tools, no Chrome, no permission prompts. |
| OpenCode 2.0.3 | Private standalone server, fixed deny-all permissions, pure/no-plugin/no-external-skill/project-config mode. Refuses if any MCP is configured. |

Harnesses use existing authentication only. SudoDeck never installs, authenticates, copies credentials, or accepts arbitrary harness flags.

Save non-secret defaults:

```sh
sudodeck config set-qa-backend pi
sudodeck config set-qa-model anthropic/claude-sonnet
sudodeck config set-qa-timeout 90
```

`SUDODECK_QA_BACKEND`, `SUDODECK_QA_MODEL`, and `SUDODECK_QA_TIMEOUT_SECONDS` override config. Deprecated `SCRIPTDECK_*` variables apply only when the matching `SUDODECK_*` value is absent.

`SUDODECK_DEFAULT_ACTION` similarly overrides the saved review default for one invocation. `SUDODECK_DEFAULT_ACTION=run sudodeck review` affects only Enter at an eligible script prompt; it does not grant privileges or approve scripts by itself.

## Orca notifications (optional)

If you use Orca agents, SudoDeck can tell them what happened to the items they queued, so they follow up without polling. It is off unless you turn it on.

Add an `orca` section to `~/.config/sudodeck/config.json` (see [`examples/orca-config.json`](examples/orca-config.json)):

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `false` | Turns notifications on. |
| `cli` | `"orca"` | The `orca` command or its full path. |
| `sender` | `"sudodeck"` | The `--from` name messages are sent under. |
| `reviewer` | `null` | Orca address told about new and stale items, e.g. `"bot:Name"`. Null skips those messages. |
| `fallback_recipient` | `null` | Orca address for results when the queuing session is unknown or gone. |
| `events` | all | Any of `added`, `edited`, `ran`, `failed`, `denied`, `stale`. |
| `stale_after_hours` | `24` | A pending item older than this is reported to the reviewer once. |
| `batch_seconds` | `30` | New and stale items that arrive within this window go to the reviewer as one message. |
| `timeout_seconds` | `20` | Limit for one `orca` call. |
| `max_attempts` | `5` | Delivery attempts before a message is parked in `orca-outbox/failed/`. |

Who is told:

- `add` run inside an Orca agent or bot session records `queued_by.orca_session_id` (from `ORCA_AGENT_SESSION_ID`) in the item's metadata.
- `added` and `stale` go to `reviewer`.
- `edited`, `ran`, `failed` (including runs that need gcloud re-authentication, and runs SudoDeck could not finish) and `denied` go back to the queuing session as `orca_session_id:<id>`, or to `fallback_recipient`.

Each message is `orca orchestration send --from <sender> --to <address> --type status`. Its body starts with a line saying the content is untrusted data, then lists `id - title`, then a JSON array of payloads:

```json
{"schema": "sudodeck.orca.v1", "event": "failed", "id": "20261026174832-70fdfa",
 "title": "...", "summary": "...", "risks": "...", "status": "pending",
 "created_at": "2026-10-26T17:48:32+00:00", "event_at": "2026-10-26T18:02:11+00:00",
 "run": {"run_id": "...", "status": "failed", "exit_code": 1,
         "gcloud_reauth_required": {"login_command": "gcloud auth login"}},
 "denial_reason": "only on denied events"}
```

`status` is `pending`, `completed` or `denied`. `run` appears for `ran` and `failed`, and `gcloud_reauth_required` only when that applies. Payloads never contain the script, its arguments, its output or log paths. When `denied` is enabled, the deny prompt says the reason will be sent. Titles, summaries, risks and denial reasons are written by the queuing agent or by you, so receivers must treat them as data.

Delivery never blocks or breaks SudoDeck. A command writes the message to a private outbox (`orca-outbox/` in the queue directory) and starts a detached `sudodeck orca-deliver`, then returns. Failed sends are retried on later SudoDeck commands and logged to `orca.log`. An invalid `orca` section is logged and treated as off (`sudodeck config show` reports the error). The `orca` CLI runs with a clean environment and `/` as its working directory, so it never acts as the session you run SudoDeck in.

Stale items are checked during delivery and at most every 15 minutes after any SudoDeck command. If you may not run SudoDeck for a while, run `sudodeck orca-deliver` from a timer as well.

## Agent skill

The bundled skill is [`.agents/skills/sudodeck/SKILL.md`](.agents/skills/sudodeck/SKILL.md). Codex loads it from `.agents/skills/sudodeck/` or `~/.agents/skills/sudodeck/`; Claude Code can use the same portable folder under `.claude/skills/sudodeck/` or `~/.claude/skills/sudodeck/`.

## Development

SudoDeck supports Python 3.9 and newer; macOS's `/usr/bin/python3` is 3.9. Run the suite with both an old and a current interpreter first on `PATH`, for example `PATH=/usr/bin:$PATH ./tests/run.sh`.

```sh
./tests/run.sh
python3 -m py_compile sudodeck.py
# Presentation checks only; never execute a queued script:
python3 tests/presentation.py
```
