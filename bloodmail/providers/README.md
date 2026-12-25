# BloodMail providers

The executable runs a native Blood package for JMAP, Microsoft Graph and the official HEY CLI. The launcher builds the package on first use. Run `./build` after editing sources. Blood 0.0.19 and curl are required for JMAP and Graph. HEY requires the official `hey` executable and its existing sign-in. Keep access tokens in the environment of the invoking process.

## Commands

```sh
./build
./bloodmail-provider jmap sync
./bloodmail-provider graph sync
./bloodmail-provider hey sync
```

Sync writes a JSON object with a `messages` array. Each message has string fields `id`, `sender`, `subject`, `body`, `date`, `folder` and `thread`, and boolean fields `unread` and `starred`. Dates retain the provider's timestamp. Failures exit nonzero without printing a partial result.

## Search

```sh
./bloodmail-provider graph search 'project invoice'
./bloodmail-provider jmap search 'project invoice'
./bloodmail-provider hey search 'project invoice'
```

Search returns the same `messages` shape as sync. The provider follows server or CLI pages internally. It rejects invalid queries, unsafe or stalled pages, and results beyond 10,000 messages or the output size limit. It returns no partial results on failure. Graph searches a quoted phrase with KQL syntax removed and excludes Trash and Junk. JMAP applies a text filter and excludes Trash and Junk. HEY delegates matching to its CLI. HEY search results do not establish the original folder or unread state, so they use `Mail` and `false`. Outlook search forwards to the IMAP provider.

Set `BLOODMAIL_JMAP_URL` to the trusted HTTPS session URL and `BLOODMAIL_JMAP_TOKEN` to its bearer access token. The session's API URL must have the same origin. The caller is responsible for obtaining and refreshing the JMAP token. Graph uses the fixed Microsoft Graph origin. Tokens are never passed in process arguments.

## Microsoft Graph sign-in

Set `BLOODMAIL_GRAPH_CLIENT_ID` to the public client's application GUID and `BLOODMAIL_GRAPH_ACCOUNT` to the expected email address. Run `./bloodmail-provider graph login` and follow the device-code prompt on stderr. The signed-in account must match the configured address. The application needs delegated `Mail.ReadWrite`, `Mail.Send`, `User.Read` and `offline_access` permissions, with public client flows enabled. Linux Secret Service and `secret-tool` are required. The refresh token is stored in the system keyring and refreshed automatically for each operation. A rotated token is saved before the access token is used.

Run `./bloodmail-provider graph logout` to remove the saved token. Alternatively, set `BLOODMAIL_GRAPH_TOKEN` to supply an access token directly. This overrides the keyring for operations until the variable is unset.

## Message actions

```sh
./bloodmail-provider graph action read <message-id>
./bloodmail-provider jmap action archive <message-id>
./bloodmail-provider hey action spam '<posting-id>:<topic-id>'
```

Graph and JMAP support `read`, `unread`, `star`, `unstar`, `archive`, `restore`, `trash`, `spam` and `unspam`. Use the ID returned by sync. A confirmed or already-satisfied action returns `{"applied":true}`. An unconfirmed write exits 6. Sync before retrying. Restore and unspam move mail to the Inbox. Graph spam moves mail to Junk Email without guaranteeing spam training. JMAP sets the standard `$junk` or `$notjunk` keyword when moving between Junk and Inbox. JMAP requires the corresponding mailbox roles.

HEY supports `read`, `unread`, `trash`, `spam` and `restore` through its CLI. Restore moves the posting to Imbox. HEY does not expose star or archive actions through the supported CLI operations. Outlook forwards its supported actions to IMAP. Arbitrary provider labels are not writable through this interface.

Sync and search normalize known Graph and JMAP roles to `Inbox`, `Sent`, `Drafts`, `Archive`, `Trash` and `Spam`, while preserving custom folder names. HEY sync uses `Inbox`, `Feed`, `Aside`, `Later`, `Trail` and `Bubble`. HEY search cannot determine a posting's box and uses `Mail`.

## Receiving attachments

```sh
./bloodmail-provider graph parts <message-id>
./bloodmail-provider jmap attachment <message-id> <part-id> <new-absolute-path>
./bloodmail-provider graph invitation <message-id>
```

Both providers accept all three commands. Parts returns an `attachments` array of objects with `part`, `name`, `contentType` and `size`. Attachment returns `{"ok":true}` after creating a new private file. It refuses existing destinations and paths through symbolic links. Downloads are limited to 16 MiB. Invitation returns `{"events":[...]}` using the IMAP calendar parser. The installed `imap/bloodmail-imap` executable must remain alongside the providers directory.

Graph lists file attachments, including inline files. Graph item and reference attachments are not supported. Graph invitations are read from the message MIME. JMAP downloads require a session `downloadUrl` on the configured HTTPS origin. Sync includes an optional `html` field when the provider supplies an HTML body. Graph derives the plain fallback from its HTML response.

## Sending

Each provider accepts one JSON object on standard input.

```sh
./bloodmail-provider graph send < message.json
./bloodmail-provider jmap send < message.json
./bloodmail-provider hey send < message.json
```

The object contains `recipient`, `subject`, `body` and optional `cc` and `bcc` strings. Recipient lists contain bare email addresses separated by commas or semicolons. Graph and JMAP accept an optional `htmlBody` string and `attachments` array of absolute file paths. Graph sends HTML when provided. JMAP sends both the plain text and HTML alternatives. Files must be regular files with no symbolic links in the path. The limit is 10 files and 2 MiB combined. HEY rejects HTML and attachments. A successful response is `{"accepted":true}`. Acceptance does not prove delivery. Exit 6 means the result may be uncertain. Check Sent and Drafts before retrying. The program never retries a send.

JMAP requires a submission account matching the mail account, a Drafts mailbox and a Sent mailbox. Select a sending address in the composer or set `BLOODMAIL_JMAP_IDENTITY` to a default identity ID. The adapter resolves the address against the current account before submission and rejects ambiguous choices. JMAP creates a draft, submits it and requests a move to Sent after submission. Graph requires mail read and send permissions as appropriate. HEY delegates authorization and submission to its CLI.

## Drafts

```sh
./bloodmail-provider graph draft < compose.json
./bloodmail-provider jmap draft < compose.json
./bloodmail-provider graph draft-send '<draft-id>' < reviewed.json
./bloodmail-provider jmap draft-send '<draft-id>' < reviewed.json
```

A draft accepts the same compose fields as a send and may have no recipient. Include the returned `id` as `draftId` in a subsequent draft request to update it. The ID is an opaque provider ID and revision pair. Sync exposes it as `draftId` together with the recipient, cc and bcc fields. `draftUnsafe` marks drafts whose full content cannot be safely reconstructed, including HTML or attachment drafts and drafts with missing metadata. Open those in the provider to preserve their content.

Graph checks the revision and uses conditional requests when changing or sending a draft. Existing Graph attachments must match the reviewed files. JMAP creates a replacement because message content is immutable. It removes the previous draft only while its blob, draft mailbox and state still match. Both providers send the reviewed compose supplied on stdin. If cleanup fails after a confirmed submission, the send remains accepted and the previous draft may remain. An unconfirmed operation can leave a draft behind. Check Drafts and Sent before retrying.

## Verification and limits

Run `blood check`, `blood test` and `./test` in this directory. The integration tests use a local TLS JMAP peer and synthetic Graph and HEY executables. They do not contact real accounts.

Sync covers visible Graph folders and their children, JMAP mailboxes and HEY's named boxes. HEY has no star state. Sync has bounded pagination and response sizes. JMAP bodies larger than the requested 4 MiB limit fail sync if the server reports truncation. JMAP cross-origin API and upload endpoints, JMAP token refresh, HEY HTML composition, and incremental sync are not implemented here. Live provider compatibility remains unverified.
