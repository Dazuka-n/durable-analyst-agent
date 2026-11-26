## What

<!-- One paragraph. Link the issue or ADR if there is one. -->

## Checklist

- [ ] Conventional Commit title (`feat(graph): ...`, `fix(api): ...`, `docs(adr): ...`)
- [ ] `make lint` and `make test` pass locally
- [ ] Integration tests added or updated if an adapter changed (`make test-integration`)
- [ ] Graph / prompt / tool-schema changes: eval re-run (`make eval`), results in the PR, and `tests/evals/baseline.json` updated deliberately (not just regenerated to make the gate green)
- [ ] Sandbox flags unchanged (`--network none`, read-only root, memory/CPU limits, tmpfs workspace, non-root user) or ADR-003 updated
- [ ] New config knob: added to `core/config.py`, `.env.example` and `infra/docker/compose.yml`
- [ ] New endpoint or status value: `scripts/demo.sh` / `scripts/crash_demo.sh` still run end to end
- [ ] Architecture rules kept (`api -> services -> adapters/domain`, DI, no I/O in `domain/`)
- [ ] ADR added or amended if a decision changed
