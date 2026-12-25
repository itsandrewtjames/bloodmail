# Mail CLI

Run the CLI through `run-linux cli`. Reads and previews use the local mailbox cache. The app must be closed for a confirmed change or send to acquire the cache lock.

## Send

Supply the message body as UTF-8 on standard input. For example, preview a synthetic message with

```sh
printf 'Hello.\n' | ./run-linux cli send --account me@example.org \
  --to recipient@example.org --subject 'Example' --json
```

Repeat the command with `--confirm` to send. Each invocation takes its own input, so provide the same body and options again. The preview is not a saved authorization or a frozen attachment snapshot. Repeat `--to`, `--cc`, `--bcc`, and `--attach` as needed. At least one bare To address is required. `--from` accepts a Gmail sender address, with non-primary aliases verified by Gmail when sending. Other providers use their configured sender.

Attachments must be absolute paths to regular files without symbolic links in the path. Up to ten files are accepted, with a 16 MiB total limit and lower provider limits where applicable. HEY sending is disabled in the CLI because its provider passes message headers in process arguments. The native app remains available for that provider.

The preview includes the body and recipients in standard output. Redirect it only to a destination appropriate for that content. Subject and recipient options are visible in the CLI's own process arguments. The message body and outgoing request are not passed in child process arguments.

Confirmed sends stage a private local draft and use the native mail worker. A valid delivery receipt marks the local message as sent. If delivery is unconfirmed, the draft remains pending for the app to reconcile. Check Sent before retrying. Confirmed sends and mailbox changes cannot use a custom cache path.

## Verification

Run `python3 cli/test_cli.py` with the Blood toolchain and `jq` installed. The tests compile in a temporary directory and use synthetic caches and a fake worker.
