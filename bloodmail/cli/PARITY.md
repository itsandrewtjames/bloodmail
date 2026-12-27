# BloodMail CLI comparison with Omamail

The [Omamail reference](https://github.com/huacnlee/omamail/tree/bb6168bae6a335cb9389d51bd98c960c2b1cce81/core/src/cli) is `core/src/cli/{mod,mail,output,call}.rs` and the mail contracts in `core/src/mail/`. BloodMail keeps its native CLI behavior by default. Use `--structured --json` for the compatible mail command envelopes.

| Area | BloodMail behavior |
| --- | --- |
| Commands | List, read, mark, archive, trash, spam, send, account and provider lists, info, version, and message parse are available. Native search and show remain available. |
| Mutation consent | Changes preview by default. Registered actions check capabilities and destinations, resolve JMAP conversation targets and reconcile confirmed IDs with the cache. The native cache path still uses the local worker. Unconfirmed sends require reconciliation. |
| Provider discovery | Structured mode returns provider descriptions, auth types, and capability flags. These describe provider ceilings, not permissions for a connected account. Native mode retains its short list. |
| Ordering | Cached lists and searches sort by received instant across Gmail milliseconds, ISO dates with offsets and fractions, and RFC mail dates. Local pending drafts come first. Unknown dates come last. Ties keep cache order. |
| Pagination | Cached tokens bind the snapshot, account, mailbox, and query. Provider tokens use each adapter’s paging rules. |
| Message parse | Uses the local MIME parser with a 16 MiB input bound. It does not open the cache or a provider connection. |
| Account selection | Structured mode uses the active registered account when available. Explicit caches and standalone fixtures retain cache-based selection. |
| Reads and search | Structured mode queries registered providers through a read-only bridge. Native mode and explicit caches retain local reads. Provider reads project body text, attachment metadata, a sanitized document, validated links and unsubscribe information. The reader strips document attributes. JMAP verifies thread and mailbox membership before exposing message IDs. HEY thread entries lack routable message IDs and stay out of this list. Some adapters cannot distinguish a plain alternative from text derived from HTML. |
| Send | Registered RPC sends validate the sender and attachment names and sizes, then queue MIME with embedded file bytes. Reusing a send ID with a different payload fails. Preview and execution read their inputs separately. The persistent server accepts work asynchronously. Both one-shot paths wait for terminal state. Check the outbox state on raw calls and the exit status on the send command. |
| Backend calls | Use `serve` for newline-delimited JSON-RPC or `call METHOD` with parameters on stdin. Read `system.info` for the registered API v11 methods. Unknown methods fail explicitly. A matching API version alone does not imply complete coverage. |

The CLI builds as a separate Blood package. `test_timestamp_parser_matches_ui` and `test_direction_matches_ui` check its copies of the timestamp and text direction code against the UI. Timezone-free values are interpreted as UTC for ordering.

Run `python3 cli/test_cli.py`, `python3 cli/test_worker_batch.py`, `python3 cli/test_remote.py`, and `python3 imap/test-remote-read` with the Blood toolchain and the documented local build dependencies. The tests use synthetic caches, workers, provider endpoints, and loopback IMAP fixtures.

## Backend validation

After building the CLI and IMAP parser, run `python3 cli/test_contract.py`. It compares the entire `system.info` inventory against the [pinned contract fixture](../tests/fixtures/backend-api.json) and executes the reference cases in a temporary home with a synthetic registry and fake keyring. All 207 names match. All 97 examples passed, including 61 expected errors. The examples exercise 49 distinct methods. An inventory match and these examples leave other inputs and provider behavior unverified.

### Dispatch coverage

From the BloodMail directory in a Git checkout, run `tests/rpc-coverage` with the build dependencies on PATH and enough temporary space for a second build. It copies tracked working files and local Blood packages, instruments only the disposable CLI, then runs the RPC suites from `tests/regression`. The test records registered method names in two sets according to whether the handler returned an RPC error. It also checks the server's separate shutdown path. Missing successful calls fail the run. No instrumented binary is installed.

On Linux ARM64, all 207 registered methods accepted a synthetic call. A queued request can succeed at dispatch and fail later. Separate tests inspect settlement notifications, provider calls, state changes, saved bytes and refusal paths. The count measures reachability and successful dispatch. It cannot establish full input coverage or production service behavior.

## Persistent connections

Use `bloodmail cli serve` with trusted local input. Each line contains a JSON-RPC frame. Match responses by ID and route notifications separately. An individual read with a request token can finish after a later frame. Cancellation stops the supervised process for eligible IMAP, JMAP and Microsoft 365 reads. Batched calls and writes run serially. Gmail settlements drain after each frame. A queued receipt confirms admission only.

The server watches registered accounts for revision changes. `accounts.changed` carries only the new revision. `mail.updated` reports watched mailbox changes. A session that submits a delayed send or requests its account snapshot can receive `outbox.changed` summaries. Message payloads and worker leases stay private. Interrupted sends with an uncertain outcome need review before retrying. The synthetic event and cancellation checks live in `test_change_events.py`, `test_read_async.py` and `test_remote.py`.

## Boundaries

Direct backend methods can access private files and change account data. The revision-checked RPC account registry and credentials use separate storage from desktop login. Saving the registry does not provision credentials or change desktop defaults. The reader supports a conservative HTML subset. Provider tests use synthetic endpoints, fixtures and loopback peers. They do not confirm production grants, delivery, push timing, or every provider limit.
