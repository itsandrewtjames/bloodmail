# BloodMail CLI

Run the CLI through `run-linux cli`. The default commands read the local mailbox cache. A confirmed cache change or native send needs the cache lock. Close the app if it holds that lock.

## Structured commands

Use `--structured --json` to wrap mail command results in an `ok` and `result` envelope. Errors use `ok: false` and an error code. Account and provider listings retain their usual JSON shape.

```sh
./run-linux cli --structured list --account me@example.org --json
./run-linux cli --structured read MESSAGE_ID --account me@example.org --json
./run-linux cli --structured mark star MESSAGE_ID --account me@example.org --json
./run-linux cli --structured archive MESSAGE_ID --account me@example.org --execute --json
```

Omit `--execute` to preview mutations. The native `--confirm` flag remains available. If the cache contains several accounts, select one with `--account`. List queries stay within the selected mailbox in Structured mode. The native `search` command searches across cached folders.

With a registered profile, `--structured` lists and reads mail through the provider. An explicit cache uses a local snapshot. A preview can query sender identities and read the selected files.

## Reviewing mailbox changes

With a registered account, preview a change before applying it. `requestedIds` records the input, including repeated IDs. `targetIds` lists the messages the operation will affect. For JMAP this can include other messages in the same conversation. The preview checks visible folders and provider capabilities, so it may contact the provider.

For IDs beginning with a dash, put the options before the message IDs and use `--` to end option parsing.

```sh
./run-linux cli --structured --json --account me@example.org mark star -- --example-id
```

Check `succeededIds` and `failedIds` after execution. If any target lacks confirmation, the one-shot command returns a failure status with the receipt. The persistent server returns the per-message result. Review unconfirmed changes before retrying.

## Backend calls

Use trusted local input. Backend methods can read files, change accounts and send mail.

```sh
printf '{}\n' | ./run-linux cli call system.info --json
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"system.info","params":{}}' | ./run-linux cli serve
```

The persistent server accepts one JSON-RPC frame per line. Match replies by ID and handle notifications separately. For an executed `mail.send`, use the returned send ID to follow the outbox. Acceptance alone does not confirm delivery. A one-shot `call mail.send` waits for a terminal outbox state. Both `call mail.send` and `--structured send --execute` exit with an error if delivery is uncertain. The JSON response keeps the outbox receipt. Check Sent before retrying.

See [the CLI comparison](PARITY.md) for supported behavior and remaining differences.

Lists and searches order cached messages by their received instant across provider date formats. Pending local drafts appear first. Messages with unknown dates appear last, and equal timestamps retain their cache order. Pagination uses the same ordering and invalidates its token when the cache changes.

## Parse a message

```sh
./run-linux cli --structured message parse --json < message.eml
```

This command reads up to 16 MiB of RFC 822 bytes from standard input and returns the MIME tree directly. Leaf bodies contain URL-safe, unpadded base64 data. Headers remain encoded and folded lines are unfolded. The parser uses the local IMAP executable without accessing an account or mailbox cache. HTML in the result remains untrusted.

## Send

Supply the message body as UTF-8 on standard input. For example, preview a synthetic message with

```sh
printf 'Hello.\n' | ./run-linux cli send --account me@example.org \
  --to recipient@example.org --subject 'Example' --json
```

Repeat the command with `--execute` or `--confirm` to send. Each invocation takes its own input, so provide the same body and options again. The preview is not a saved authorization or a frozen attachment snapshot. Repeat `--to`, `--cc`, `--bcc`, and `--attach` as needed. Native mode requires at least one bare To address. Registered Structured sends accept display names and deduplicate recipients across To, Cc and Bcc. `--from` accepts a Gmail or JMAP sender address, with non-primary aliases verified by the provider when sending. Other providers use their configured sender.

Attachments must be absolute paths to regular files without symbolic links in the path. The CLI checks up to 32 files totaling 20 MiB. Provider limits on encoded message size can be lower. A registered RPC send verifies the supplied name and byte count, then stores the attachment bytes inside the queued MIME message. HEY sending requires an enabled local HEY profile. The preview shows its address. The HEY CLI receives recipients and the subject in process arguments, which local processes may be able to inspect. The body stays on standard input. HEY uploads require support from the installed HEY CLI.

The preview includes the body and recipients in standard output. Redirect it only to a destination appropriate for that content. Subject and recipient options are visible in the CLI's own process arguments. The message body and outgoing request are not passed in child process arguments.

Confirmed native-mode sends stage a private local draft and use the native mail worker. A valid delivery receipt marks the local message as sent. If delivery is unconfirmed, the draft remains pending for the app to reconcile. Check Sent before retrying. Confirmed sends and mailbox changes cannot use a custom cache path.

## Verification

Run `python3 cli/test_cli.py` with the Blood toolchain, OpenSSL development libraries and `jq` installed. The tests compile the CLI and MIME parser in a temporary directory and use synthetic messages, caches and a fake worker.
