# Omamail CLI comparison

The reference is `core/src/cli/{mod,mail,output,call}.rs` and the mail contracts in `core/src/mail/`. BloodMail keeps its native CLI behavior by default. Use `--omamail --json` for the compatible mail command envelopes.

| Area | BloodMail behavior |
| --- | --- |
| Commands | List, read, mark, archive, trash, spam, send, account and provider lists, info, version, and message parse are available. Native search and show remain available. |
| Mutation consent | Changes preview by default. `--execute` and `--confirm` use the native worker and cache lock. Unconfirmed sends remain pending for reconciliation. |
| Provider discovery | Omamail mode returns provider descriptions, auth types, and capability flags. These describe provider ceilings, not permissions for a connected account. Native mode retains its short list. |
| Ordering | Cached lists and searches sort by received instant across Gmail milliseconds, ISO dates with offsets and fractions, and RFC mail dates. Local pending drafts come first. Unknown dates come last. Ties keep cache order. |
| Pagination | Cached tokens bind the snapshot, account, mailbox, and query. Provider tokens use each adapter’s paging rules. |
| Message parse | Uses the local MIME parser with a 16 MiB input bound. It does not open the cache or a provider connection. |
| Account selection | Omamail mode uses the active registered account when available. Explicit caches and standalone fixtures retain cache-based selection. |
| Reads and search | Omamail mode queries registered providers through a read-only bridge. Native mode and explicit caches retain local reads. Provider reads project plain text and attachment metadata into the reader envelope. Rich HTML formatting and link extraction remain limited. |
| Send | The native worker enforces its provider-specific limits and sender checks. Preview and execution read their inputs separately. |
| Backend calls | Use `serve` for newline-delimited JSON-RPC or `call METHOD` with parameters on stdin. Read `system.info` for the implemented subset of API v11. Unknown methods fail explicitly. A matching API version alone does not imply complete coverage. |

The CLI timestamp parser is copied from the UI parser because the CLI builds as a separate Blood package. `test_timestamp_parser_matches_ui` detects drift. Timezone-free values are interpreted as UTC for ordering.

Run `python3 cli/test_cli.py`, `python3 cli/test_worker_batch.py`, `python3 cli/test_remote.py`, and `python3 imap/test-remote-read` with the Blood toolchain and the documented local build dependencies. The tests use synthetic caches, workers, provider endpoints, and loopback IMAP fixtures.

## Backend validation

Run `python3 cli/test_contract.py` after building the CLI and IMAP parser. This uses the fork's own `core/backend-api.json` with an isolated home, synthetic registry, fake keyring and local parser. The first integrated run covered 43 of 97 reference cases. The test count covers individual examples, including errors, and does not measure method completeness.

The RPC cache and credentials have separate namespaces from desktop login secrets. The reader uses a conservative HTML subset. Contact refresh uses an existing Google grant or a matching IMAP server. Remote writes through mail commands still require the native worker's account and cache checks. Use trusted local input only. Direct backend methods can read private files and change account data.

The next isolated checkpoint exposed 114 distinct methods and exercised 83 upstream cases. It added Gmail resource calls and ordered ticket settlements, draft recovery, a private delayed-send ledger, session reader keys, MIME composition, calendar bridges, account projections and assistant jobs. A queued receipt confirms admission only. Delayed sends from this checkpoint can deliver through Gmail. Other providers require their own RPC send adapters. Interrupted attempts become unknown and are never retried automatically.

The server processes frames serially. Cancellation can suppress later work but cannot interrupt a provider process already running within a frame. Gmail settlements drain after each frame. Reader styling, provider coverage, concurrent requests and delivery notifications still need independent verification. The RPC account registry is private and revision-checked. Editing it does not create provider credentials or change desktop defaults.
