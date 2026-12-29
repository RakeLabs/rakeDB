# Test fixtures

All data in this directory is **synthetic** and safe to publish:

- Names, phone-like ids, device ids and hostnames are generated for tests. Any
  resemblance to real records is coincidental.
- `day1/` and `day2/` model the same synthetic record across two dump dates so
  tests can compare them.
- `day2/20files.json` is a small JSONL-shaped sample used by the remote-mode
  benchmark to represent a folder with additional files. It is not production data.

When adding fixtures, do not commit real dumps, credentials, internal hostnames or
customer identifiers.
