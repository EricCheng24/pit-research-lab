# Contributing

Run `uv sync --locked --python 3.12` and `make check` before sharing a change.
Use the [testing guide](testing.md) for fixtures and the
[native database guide](c03-c-native-data.md) to verify persistence changes
against a separately allocated target. Include the exact commands and results
in the change summary. Keep credentials, private logs, data and backups outside
Git.
