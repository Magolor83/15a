#!/usr/bin/env python3
"""Attach to the latest run of a scheduled Managed Agents deployment and talk to it.

1. Lists the deployment's runs (each successful scheduled run created a session).
2. Picks the newest run that has a session.
3. Opens that session's event stream, then sends a user.message.
4. Prints agent.message text as it arrives, and exits when the agent goes idle
   after answering, or as soon as something fails.

Exit codes: 0 on success, 1 on any API or session error, 130 on Ctrl-C.
"""

from __future__ import annotations

import argparse
import sys

import anthropic

DEFAULT_DEPLOYMENT_ID = "depl_01BPM6NiMJggNSFQKiMaLhKJ"
DEFAULT_MESSAGE = "Summarize what this run has done so far and flag anything that needs my attention."


def err(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def latest_run_with_session(client: anthropic.Anthropic, deployment_id: str):
    """Print every run of the deployment and return the newest one that created a session."""
    latest = None
    print(f"Runs for {deployment_id}:")
    # The SDK auto-paginates. Runs whose session creation failed carry `error` instead of `session_id`.
    for run in client.beta.deployment_runs.list(deployment_id=deployment_id, limit=100):
        outcome = run.session_id or f"FAILED ({run.error.type})"
        print(f"  {run.created_at:%Y-%m-%d %H:%M:%S}  {run.id}  {run.trigger_context.type:<8}  {outcome}")
        if run.session_id and (latest is None or run.created_at > latest.created_at):
            latest = run
    return latest


def converse(client: anthropic.Anthropic, session_id: str, text: str) -> int:
    session = client.beta.sessions.retrieve(session_id)
    print(f"\nSession {session_id} is {session.status}")
    print(f"Trace: https://platform.claude.com/workspaces/default/sessions/{session_id}\n")
    if session.status == "terminated":
        err("Session is terminated and can't accept messages.")
        return 1

    # Stream first, then send: the stream only delivers events emitted after it opens.
    with client.beta.sessions.events.stream(session_id) as stream:
        sent = client.beta.sessions.events.send(
            session_id,
            events=[{"type": "user.message", "content": [{"type": "text", "text": text}]}],
        )
        my_event_id = sent.data[0].id if sent.data else None
        # A scheduled run may still be working on its own kickoff; our message queues behind it.
        # Only an idle that comes after the agent picked up our message ends this conversation.
        picked_up = my_event_id is None

        for event in stream:
            if event.type == "user.message" and event.id == my_event_id and event.processed_at:
                picked_up = True

            elif event.type == "agent.message":
                for block in event.content:
                    if block.type == "text":
                        print(block.text, end="", flush=True)
                print(flush=True)

            elif event.type in ("agent.tool_use", "agent.mcp_tool_use") and event.evaluated_permission == "ask":
                # This monitor doesn't approve tool calls; deny so the session doesn't wait forever.
                err(f"[denying tool call: {event.name}]")
                client.beta.sessions.events.send(
                    session_id,
                    events=[{
                        "type": "user.tool_confirmation",
                        "tool_use_id": event.id,
                        "result": "deny",
                        "deny_message": "Tool approval isn't available from the monitoring client.",
                    }],
                )

            elif event.type == "agent.custom_tool_use":
                err(f"Agent called custom tool '{event.name}', which this monitor can't run. "
                    "The session will wait for a user.custom_tool_result.")
                return 1

            elif event.type == "session.error":
                e = event.error
                if e.retry_status.type == "retrying":
                    err(f"[session error, retrying: {e.type}: {e.message}]")
                    continue
                err(f"Session error ({e.retry_status.type}): {e.type}: {e.message}")
                return 1

            elif event.type == "session.status_idle":
                reason = event.stop_reason.type
                if reason == "requires_action":
                    continue  # waiting on a tool confirmation handled above
                if reason == "retries_exhausted":
                    err("Session stopped: retries exhausted.")
                    return 1
                if reason == "budget_reached":
                    err("Session paused: its budget is used up. Raise or remove the budget to continue.")
                    return 1
                if not picked_up:
                    continue  # idle from the run's earlier work; our message is still queued
                if reason == "refusal":
                    err(f"Agent declined to answer: {event.stop_details}")
                    return 1
                print("--- agent idle ---")
                return 0

            elif event.type == "session.status_terminated":
                err("Session terminated.")
                return 1

    err("Event stream closed before the agent finished.")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--deployment", default=DEFAULT_DEPLOYMENT_ID, help="deployment ID (depl_...)")
    parser.add_argument("-m", "--message", default=DEFAULT_MESSAGE, help="text to send to the agent")
    args = parser.parse_args()

    # Credentials: ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN, or an `ant auth login` profile.
    client = anthropic.Anthropic()
    try:
        run = latest_run_with_session(client, args.deployment)
        if run is None:
            err("No run of this deployment has created a session yet.")
            return 1
        print(f"\nLatest run: {run.id} ({run.created_at:%Y-%m-%d %H:%M:%S})")
        return converse(client, run.session_id, args.message)
    except anthropic.AuthenticationError:
        err("Authentication failed: set ANTHROPIC_API_KEY or run `ant auth login`.")
    except anthropic.PermissionDeniedError as e:
        err(f"Permission denied: {e.message}")
    except anthropic.NotFoundError as e:
        err(f"Not found (check the deployment ID and workspace): {e.message}")
    except anthropic.BadRequestError as e:
        # e.g. the session is waiting on a tool confirmation or paused at its budget,
        # where only settle events are accepted and a user.message is rejected.
        err(f"Request rejected: {e.message}")
    except anthropic.RateLimitError as e:
        err(f"Rate limited, try again later: {e.message}")
    except anthropic.APIStatusError as e:
        err(f"API error {e.status_code}: {e.message}")
    except anthropic.APIConnectionError as e:
        err(f"Connection problem: {e}")
    except KeyboardInterrupt:
        err("\nInterrupted.")
        return 130
    return 1


if __name__ == "__main__":
    sys.exit(main())
