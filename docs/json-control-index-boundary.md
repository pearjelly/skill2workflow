# Local JSON Control-Index Boundary

`state import-json` reads the registry of a historical JSON workspace. The
current CLI stores new registry versions in SQLite. See the
[JSON interchange guide](upgrade-migration.md#json-interchange) to migrate a
historical directory.

## Fixed contract

The importer applies an **8,388,608-byte (8 MiB)** limit to
`workflows/index.json`. It requires a regular file, uses `O_NOFOLLOW` where
available, and verifies the file's identity and size before and after reading
it. Symlinks, replaced indexes, and files that exceed the limit fail before
JSON decoding.
The importer also rejects duplicate keys, verifies each record's version
identity and validates its workflow artifact before publishing a new SQLite
workspace. Protect the source index and migrated control state as private
workspace data.

## Verification

```bash
PYTHONPATH=src python3 -m unittest tests.test_json_exchange tests.test_storage -v
```

The regression suites exercise legacy JSON imports, size bounds and file races.
