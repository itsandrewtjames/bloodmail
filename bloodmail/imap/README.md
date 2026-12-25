# IMAP and SMTP provider

Build the Linux provider with Blood 0.0.19 and OpenSSL development files.

```sh
./build
```

The build runs Blood tests and synthetic CLI tests. The CLI tests require Python 3 and the `openssl` command. They use loopback peers and temporary files. They do not connect to a mail service.

## Import and sync

```sh
./bloodmail-imap import /absolute/path/message.eml
./bloodmail-imap import /absolute/path/Maildir
./bloodmail-imap sync
```

Each command prints `{"messages":[...]}`. Messages have string fields `id`, `sender`, `subject`, `body`, `date`, `folder`, and `thread`, plus boolean fields `unread` and `starred`. A Maildir import reads `cur` and `new` and leaves the source unchanged. Local IDs contain the input path. Keep that path available to open attachments later.

Configure sync with `BLOODMAIL_IMAP_HOST`, `BLOODMAIL_IMAP_PORT`, `BLOODMAIL_IMAP_USER`, `BLOODMAIL_IMAP_PASSWORD`, and optional `BLOODMAIL_IMAP_FOLDER`. The default port is 993 and the default folder is Inbox. Port 993 uses implicit TLS. Other ports require STARTTLS before login. TLS verifies the server certificate and hostname. The provider does not store credentials or print them in errors. Set environment variables through your secret manager or launcher.

Sync reads the selected folder without marking messages read. Each remote ID contains the mailbox UIDVALIDITY, UID, and folder. The provider checks UIDVALIDITY on the connection used for each later operation. Messages larger than 16 MiB cause sync to fail without returning a partial mailbox.

## Inbox changes

The app runs `idle-inbox` with a private job lease. The provider checks CAPABILITY, examines INBOX read-only and listens for up to 100 seconds. Numeric EXISTS, EXPUNGE and FETCH responses wake an ordinary refresh. They never replace cached data. Removing the lease cancels the listener. The app retries connection failures with backoff and checks unsupported servers again after an hour. Run `python3 test-watch-inbox` after building to exercise the local TLS fixture.

## Mailbox changes

```sh
./bloodmail-imap mailboxes
./bloodmail-imap read '42.7:Inbox'
./bloodmail-imap unread '42.7:Inbox'
./bloodmail-imap star '42.7:Inbox'
./bloodmail-imap unstar '42.7:Inbox'
./bloodmail-imap archive '42.7:Inbox'
./bloodmail-imap trash '42.7:Inbox'
./bloodmail-imap restore '42.7:Trash'
./bloodmail-imap restore '42.7:Trash' Inbox
```

Use IDs returned by sync. `mailboxes` prints `{"mailboxes":[{"name":"...","role":"...","delimiter":"..."}]}`. Roles come from the server's special-use attributes, with Inbox recognized by its standard name. An unrecognized role is an empty string. Set `BLOODMAIL_IMAP_ARCHIVE` or `BLOODMAIL_IMAP_TRASH` to override the corresponding destination. Set `BLOODMAIL_IMAP_RESTORE` to override the default INBOX.

Moves require MOVE, IMAP4rev2, or UIDPLUS. The UIDPLUS fallback copies the message, marks that UID deleted, and expunges that UID only. A failure after a copy can leave both copies. Sync before retrying an unconfirmed operation.

## Send

`send` reads one JSON object from standard input. The required string fields are `recipient`, `subject`, and `body`. The optional string fields `cc` and `bcc` contain comma-separated addresses. The optional `attachments` array contains absolute file paths. The provider accepts up to 10 regular files and 16 MiB total. It rejects symbolic links in the path and reads every file before connecting to SMTP.

Set `BLOODMAIL_SMTP_HOST`, `BLOODMAIL_SMTP_PORT`, `BLOODMAIL_SMTP_USER`, `BLOODMAIL_SMTP_PASSWORD`, and `BLOODMAIL_SMTP_FROM`. The default port is 587. Port 465 uses implicit TLS. Other ports require STARTTLS. The sender defaults to the SMTP user. Both credentials may be empty for a server that permits unauthenticated TLS submission.

The command prints `{"ok":true}` only after the server accepts DATA. An unconfirmed delivery can still have reached the server. Check Sent before retrying. Sending does not append a copy to a Sent mailbox.

## Attachments and invitations

```sh
./bloodmail-imap parts '42.7:Inbox'
./bloodmail-imap attachment '42.7:Inbox' 2 /absolute/path/new-file
./bloodmail-imap invitation '42.7:Inbox'
```

Use a `local:/absolute/path/message.eml` ID for imported mail. `parts` prints attachment IDs, names, MIME types, and decoded sizes. `attachment` creates a new file with mode 0600. It refuses existing files, relative paths, and symlinks in the destination path. Never use a sender-provided filename as a destination without choosing a safe path.

`invitation` returns `{"events":[...]}` for calendar MIME parts. Date values retain their iCalendar spelling and timezone identifier. The parser does not expand recurrence rules or send responses.

The `mail-parts` helper accepts the same commands and also supports `gmail:MESSAGE_ID`. Set `BLOODMAIL_GMAIL_ACCOUNT` to select a Gmail account. Gmail calendar discovery depends on the Gmail provider exposing the part as an attachment. The helper uses private temporary files and the same exclusive destination writer.

The `parts-worker` program runs attachment inspection or saving outside the UI event loop. It writes results below `BLOODMAIL_DIR` for the application to read.
