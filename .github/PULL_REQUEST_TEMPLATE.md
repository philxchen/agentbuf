## Summary

- What changed and why?
- Does this change affect the `AGBUF001` wire format, `Reference` JSON schema, verification order, or closed 31-code `AgentBufError` registry? (Yes / No)

## Security & TCB Checklist

- [ ] `src/agentbuf/` remains pure Python 3.11+ standard library (`dependencies = []`) with no `eval`/`exec`/`pickle`, global layout caches, or validation bypasses.
- [ ] Any protocol or error-code changes are synchronized across `PROTOCOL.md`, `tests/vectors.py`, and regression/differential tests.
- [ ] Any GitHub Actions changes keep top-level `permissions: {}`, `persist-credentials: false`, and full 40-character commit SHA pinning.
- [ ] No private local paths, secrets, or compiled binary artifacts are introduced (`scripts/check_release.py` passes).

## Verification

List OS, Python version, and commands run locally:

```sh
# Example:
# PYTHONPATH=src uv --no-cache run --no-project python -B -m unittest discover -s tests -v
# uv --no-cache run --no-project python -B scripts/check_release.py
```
