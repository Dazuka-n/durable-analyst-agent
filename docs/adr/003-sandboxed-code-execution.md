# ADR-003: Execute agent-written Python in a throwaway container, never in the service process

Status: Accepted · Date: 2026-12-01

## Context
The analyst agent writes pandas code to transform query results and produce
charts. That code is model-generated from user input; it must be treated as
untrusted. It needs the query result as input and must return a small artefact
(table, PNG, text), nothing else.

## Options considered
1. **`exec()` in the API process** with a restricted globals dict. Escapable;
   one infinite loop takes the service down.
2. **Subprocess with a timeout.** Same filesystem and network as the service.
3. **One short-lived Docker container per execution** (`python:3.12-slim` with
   pandas/matplotlib preinstalled), no network, read-only root filesystem, memory
   and CPU limits, a tmpfs workspace, input passed as a file, output collected
   from the workspace, hard timeout, container removed afterwards.
4. **A hosted sandbox API (e2b).** Same isolation story, no Docker socket
   needed, a vendor and a per-second bill.

## Decision
Option 3 behind a `CodeSandbox` port, with option 4 as a second adapter
selected by `SANDBOX_BACKEND=docker|e2b`. The Docker adapter talks to the daemon
via the Docker SDK; in compose the API container mounts the socket and in ECS
this becomes a sidecar-less Docker-in-Docker task only in dev. Prod on hosted
infra uses the e2b adapter.

## Consequences
+ Model-written code cannot touch the service, the database credentials, or the
  network. Resource exhaustion is bounded by the container limits.
+ Swapping sandboxes is a config change; the eval runs against the Docker
  adapter with testcontainers.
- Cold start ~1 s per execution with a pre-pulled image; acceptable for an
  analyst agent, documented in the latency table.
- Mounting the Docker socket into the API container is a dev-only convenience and
  is called out as such in `infra/docker/compose.yml`.
