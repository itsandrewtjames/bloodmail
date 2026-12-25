# Omamail CLI comparison

The reference is `core/src/cli/{mod,mail,output,call}.rs` and the mail contracts in `core/src/mail/`. BloodMail keeps its native CLI behavior by default. Use `--omamail --json` for the compatible mail command envelopes.

| Area | BloodMail behavior |
| --- | --- |
| Commands | List, read, mark, archive, trash, spam, send, account and provider lists, info, version, and message parse are available. Native search and show remain available. |
| Mutation consent | Changes preview by default. `--execute` and `--confirm` use the native worker and cache lock. Unconfirmed sends remain pending for reconciliation. |
| Provider discovery | Omamail mode returns provider descriptions, auth types, and capability flags. These describe provider ceilings, not permissions for a connected account. Native mode retains its short list. |
| Ordering | Cached lists and searches sort by received instant across Gmail milliseconds, ISO dates with offsets and fractions, and RFC mail dates. Local pending drafts come first. Unknown dates come last. Ties keep cache order. |
| Pagination | Tokens bind the cache snapshot, account, mailbox, and query. A changed cache invalidates a token. |
| Message parse | Uses the local MIME parser with a 16 MiB input bound. It does not open the cache or a provider connection. |
| Account selection | The CLI discovers accounts from cached messages. Without an explicit account it selects only a unique cached account. The upstream CLI uses the active account registry. |
| Reads and search | The CLI reads the local cache and supports a limited search syntax. Upstream queries providers and returns provider-native reader content. Cache results can be incomplete or stale. |
| Send | The native worker enforces its provider-specific limits and sender checks. Preview and execution read their inputs separately. |
| Backend calls | Persistent JSON-RPC serving, arbitrary `call` methods, and agent worker commands are not exposed by this CLI. |

The CLI timestamp parser is copied from the UI parser because the CLI builds as a separate Blood package. `test_timestamp_parser_matches_ui` detects drift. Timezone-free values are interpreted as UTC for ordering.

Run `python3 cli/test_cli.py` and `python3 cli/test_worker_batch.py` with the Blood toolchain and the documented local build dependencies. The tests compile temporary executables and use synthetic caches and workers.
