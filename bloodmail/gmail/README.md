# Gmail provider

Build the Linux provider with Blood 0.0.19 and `curl`. Saving Google credentials requires `secret-tool`, a desktop D-Bus session and an unlocked Secret Service keyring.

```sh
./build-linux
./test-provider
```

Create a Google OAuth desktop client with Gmail API access. Save its downloaded JSON file with mode 0600. Configure and connect the account with these commands.

```sh
./bloodmail-gmail setup /path/to/client.json
./bloodmail-gmail login
./bloodmail-gmail sync
```

The provider stores the account in `$XDG_DATA_HOME/bloodmail-gmail`, or `~/.local/share/bloodmail-gmail` when the variable is unset. Set `BLOODMAIL_GMAIL_DIR` to use a different absolute directory. The directory must be private. Login uses a loopback callback and PKCE.

## Commands

- `sync [inbox|sent|drafts|trash|spam|starred|archive|all]` prints a JSON object containing `messages`. The default folder is Inbox.
- `get ID` prints one message as JSON without marking it read.
- `send` reads JSON from standard input. The object contains `recipient`, `subject`, `body`, and optional `cc` and `bcc` strings.
- `draft` reads the same JSON and creates a draft. Set `draftId` to replace an existing draft.
- `draft-get DRAFT_ID` prints a draft as a message view.
- `draft-send DRAFT_ID` reads reviewed compose JSON and sends it as the specified draft.
- `archive ID`, `trash ID`, `restore ID`, `read ID`, `unread ID`, `star ID`, and `unstar ID` update a message.
- `labels` lists labels. `label ID add|remove LABEL` changes label membership.

Message dates use Gmail's Unix millisecond timestamp when available. Message bodies contain the first inline plain-text part or the Gmail snippet. Views also include `html` when an inline HTML part is available. Treat HTML as untrusted. Render it in an isolated context that blocks scripts and network requests. Sending supports plain text only. A failed send may have reached Gmail. Check Sent before retrying.

Tests use a local fake `curl` and a loopback OAuth callback. They do not contact Google.

## Accounts and replies

Run `login` again to connect another Google account. The most recently connected account is the default. Use `accounts` to list connected addresses. Prefix any mail command with `--account EMAIL` to select an account.

`search QUERY` uses Gmail search syntax and prints the same JSON shape as `sync`. `reply-info ID` prints the thread ID, original subject, reply recipient, and headers for a reply. Pass `threadId`, `inReplyTo`, and `references` in the JSON for `send` or `draft` to preserve the thread. Gmail also requires a matching subject for a threaded reply.

Gmail assigns separate IDs to drafts and their messages. Updating a draft can change its message ID. Use `draftId` for draft commands and `id` for message commands. Draft views include `bcc`, `inReplyTo`, `references`, and `thread` for resuming replies. Pass `thread` as `threadId` when composing.

`draftUnsafe` is true when a draft cannot be safely represented as plain text. Examples include drafts with attachments, HTML, or incomplete body data. Avoid replacing such drafts with the plain-text compose JSON. A failed draft creation may have reached Gmail. Check Drafts before retrying.

## Attachments

Run `attachments ID` to list attachment IDs, names, types, and sizes. Run `download ID ATTACHMENT_ID DEST` to save an attachment to a new file. The command refuses an existing destination and creates the file with mode 0600. Choose the destination yourself. Do not use an untrusted attachment name as a path.

## Secret Service

The provider stores OAuth secrets in Secret Service. The private account files retain only nonsecret metadata. Existing private-file accounts remain readable and move to Secret Service on the next successful save.

If Secret Service is unavailable or locked, credential saves fail. Check that `secret-tool` is installed, the session bus is available and the keyring is unlocked. No new plaintext credentials are written. A token refresh that needs a save also requires Secret Service.

For `send` and `draft`, add an optional `attachments` array of absolute file paths to the JSON. Each file must be a regular file and cannot be a symlink. The provider accepts at most 10 files, 8 MiB per file, and 16 MiB of combined body and attachment data. Attachments use the file's basename and are sent as binary data.
