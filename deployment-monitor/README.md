# Deployment monitor

Small CLI that attaches to the latest run of the scheduled Managed Agents deployment
`depl_01BPM6NiMJggNSFQKiMaLhKJ`, sends the agent a message, and prints its reply as it streams.

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=...   # or run `ant auth login` once
python monitor.py -m "What did tonight's run find?"
```

Options: `--deployment depl_...` to watch another deployment, `-m/--message` for the text to send.

How it works:

1. `client.beta.deployment_runs.list(deployment_id=...)` prints every run; it picks the newest one that created a session (failed runs have `error` and no `session_id`).
2. Opens `client.beta.sessions.events.stream(session_id)` **before** sending, so no events are missed.
3. Sends a `user.message` with `client.beta.sessions.events.send(...)`.
4. Prints `agent.message` text. It ends on `session.status_idle` once the agent has picked up your message. If the scheduled run is still busy, your message waits in the queue, and an idle from the run's own earlier work is skipped.

Exits with code 1 on API errors (bad key, unknown deployment, rate limits, network), on a non-retrying `session.error`, `retries_exhausted`, `budget_reached`, a refusal, or a terminated session. Retrying session errors are logged and the stream continues.

Limits:

- Tool calls that pause for approval are **denied** automatically.
- If the agent calls one of its custom tools, the monitor exits, because it can't run them.
- A dropped stream is not reconnected.
- A session that is waiting on an approval or is paused at its budget won't accept a new message. The API rejects it with a 400, and the monitor prints that error.
