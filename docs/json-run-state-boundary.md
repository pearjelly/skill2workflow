# Local JSON Run-State Boundary

Current execution stores run state in SQLite. Use `show --storage json` to
inspect one historical JSON run. Add `--list-gates` to read its approval
history. Follow the [JSON interchange guide](upgrade-migration.md#json-interchange)
to import the workspace before resuming or cancelling its runs.

## Fixed contract

Legacy reads cap each `runs/<run-id>.json` at **8,388,608 bytes (8 MiB)**.
The reader requires a regular file, uses `O_NOFOLLOW` where available, and
verifies its identity and size before and after reading it. Symlinks, path
replacements, growth races and oversized files fail before JSON decoding.
Import rejects duplicate keys, checks that the document's run ID matches the
filename and validates the imported checkpoints. Protect historical JSON run
files as private workspace data because they can contain business inputs and
outputs.

## Verification

```bash
PYTHONPATH=src python3 -m unittest tests.test_json_exchange tests.test_storage -v
```

The regression suites exercise legacy run import, size bounds and file races.
