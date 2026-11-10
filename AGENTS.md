# Guide for AI coding assistants

Read [CLAUDE.md](CLAUDE.md): it is the guide for any AI assistant or developer changing this repository (where
things are, how to check a change, the rules). The short version:

- The job folder is only ever read; nothing may write into it, nor anywhere on a network drive (`analyzer/readonly.py`).
- No job data in the repository: examples are made up ("Elm Street Drainage", "RFI 12").
- Run `python selftest.py` before committing (exit 0, "ALL PASSED"), and add a case for every fix.
- The database layout is shared with Civil 3D MCP and TBC MCP: see `docs/suite-knowledge.md`. How the suite's
  repositories relate: `docs/SUITE-MAP.md`.
