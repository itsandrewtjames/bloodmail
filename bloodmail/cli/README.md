# Mail CLI

Run the CLI through `run-linux cli`. Reads and previews use the local mailbox cache. The app must be closed for a confirmed change or send to acquire the cache lock.

## Omamail-style commands

Use `--omamail --json` to wrap mail command results in an `ok` and `result` envelope. Errors use `ok: false` and an error code. Account and provider listings retain their usual JSON shape.

```sh
./run-linux cli --omamail list --account me@example.org --json
./run-linux cli --omamail read MESSAGE_ID --account me@example.org --json
./run-linux cli --omamail mark star MESSAGE_ID --account me@example.org --json
./run-linux cli --omamail archive MESSAGE_ID --account me@example.org --execute --json
```

Omit `--execute` to preview mutations. The native `--confirm` flag remains available. If the cache contains several accounts, select one with `--account`. List queries stay within the selected mailbox in Omamail-style mode. The native `search` command searches across cached folders.

This mode covers the mail commands. It does not provide the upstream persistent RPC service or arbitrary backend calls. Message content comes from the local cache and can differ from a fresh upstream read.

See [the CLI comparison](PARITY.md) for supported behavior and remaining differences.

Lists and searches order cached messages by their received instant across provider date formats. Pending local drafts appear first. Messages with unknown dates appear last, and equal timestamps retain their cache order. Pagination uses the same ordering and invalidates its token when the cache changes.

## Parse a message

```sh
./run-linux cli --omamail message parse --json < message.eml
```

This command reads up to 16 MiB of RFC 822 bytes from standard input and returns the MIME tree directly. Leaf bodies contain URL-safe, unpadded base64 data. Headers remain encoded and folded lines are unfolded. The parser uses the local IMAP executable without accessing an account or mailbox cache. HTML in the result remains untrusted.

## Send

Supply the message body as UTF-8 on standard input. For example, preview a synthetic message with

```sh
printf 'Hello.\n' | ./run-linux cli send --account me@example.org \
  --to recipient@example.org --subject 'Example' --json
```

Repeat the command with `--execute` or `--confirm` to send. Each invocation takes its own input, so provide the same body and options again. The preview is not a saved authorization or a frozen attachment snapshot. Repeat `--to`, `--cc`, `--bcc`, and `--attach` as needed. At least one bare To address is required. `--from` accepts a Gmail or JMAP sender address, with non-primary aliases verified by the provider when sending. Other providers use their configured sender.

Attachments must be absolute paths to regular files without symbolic links in the path. Up to ten files are accepted, with a 16 MiB total limit and lower provider limits where applicable. HEY sending requires an enabled local HEY profile. The preview shows its address. The HEY CLI receives recipients and the subject in process arguments, which local processes may be able to inspect. The body stays on standard input. HEY uploads require support from the installed HEY CLI.

The preview includes the body and recipients in standard output. Redirect it only to a destination appropriate for that content. Subject and recipient options are visible in the CLI's own process arguments. The message body and outgoing request are not passed in child process arguments.

Confirmed sends stage a private local draft and use the native mail worker. A valid delivery receipt marks the local message as sent. If delivery is unconfirmed, the draft remains pending for the app to reconcile. Check Sent before retrying. Confirmed sends and mailbox changes cannot use a custom cache path.

## Verification

Run `python3 cli/test_cli.py` with the Blood toolchain, OpenSSL development libraries and `jq` installed. The tests compile the CLI and MIME parser in a temporary directory and use synthetic messages, caches and a fake worker.
