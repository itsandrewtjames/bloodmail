# BloodMail for Linux

BloodMail is a native Wayland mail reader and composer built with Blood 0.0.19. It shares BloodCal’s Omarchy palette and EGL renderer. It runs independently of Omamail. This is a development build. See [supported workflows and gaps](PARITY.md) before connecting an account.

## Try the demo

From this directory, use a Blood toolchain and a Linux environment with Wayland, `pkg-config`, `wayland-scanner`, `wayland-protocols` (including text-input-v3), EGL/GLES, Fontconfig, HarfBuzz, FreeType, FriBidi, OpenSSL and their development headers. The launcher and helpers use Bash, curl, jq, Python 3, iconv and util-linux. Noto Sans CJK helps display East Asian mail. Install Noto Color Emoji for monochrome fallback when the text fonts lack an emoji glyph. The build scripts also check the toolchain location used by BloodCal.

```sh
blood pkg fetch
./build-all
./run-linux --demo
```

The Linux build uses `patch` to pass Wayland pointer buttons and keyboard modifiers through the staged renderer. The demo uses synthetic mail in a separate cache. Press J or K to select, Enter to read, C to compose, / to search, or F1 for help. Press I for attachments and invitations. Alt+C opens the optional BloodCal agenda. Alt+M opens its month view. Choose Day, Week or Month, then select a time or date to create an event or edit a non-recurring local timed event. Google RSVP requests require confirmation. Esc closes a dialog. An edited draft prompts you to save or discard.

To install under your home directory, run `PREFIX="$HOME/.local" ./install-linux`. The optional flag `--with-mailto` advertises mailto support. The optional flag `--omarchy-theme` adds a Papercraft icon template. Add `--omarchy-widget` to stage the BloodMail widget in Omarchy’s plugin directory. Put the installed launcher on PATH. Left-click opens mail and right-click composes. Installation leaves mail defaults and hotkeys alone.

With a mailto-enabled install, Accounts → Default mail client and hotkeys can enable or undo the association and the two Omarchy bindings. The installed CLI offers `bloodmail default status`, `bloodmail default enable`, and `bloodmail default undo`. Enabling requires a running Hyprland session and an existing Omarchy bindings.lua. Undo preserves unrelated edits.

## Open real mail

For a local file, close the normal mailbox window, run `./run-linux import /absolute/path/message.eml` or import a Maildir, then run `./run-linux`. Keep originals available for attachments. The app stores readable mail and drafts in the private directory `$XDG_DATA_HOME/bloodmail`, defaulting to `~/.local/share/bloodmail`. This cache is unencrypted and limited to 64 MiB. Do not share it.

Accounts → Gmail accepts an absolute path to a desktop client JSON file or reuses a configured client. Accounts → Microsoft displays a sign-in code when the Graph client ID and account environment variables are configured.

On first launch choose a provider, or open Accounts with Ctrl+Shift+, later. Gmail uses a Google desktop OAuth client. Outlook uses IMAP and SMTP with XOAUTH2, while Microsoft 365 uses Graph. Both Microsoft options need a public client application ID and your sign-in address. Use browser sign-in with a loopback redirect or choose a device code. For a single-tenant work application, enter the tenant ID or domain. The mailbox keeps that tenant for later token refreshes. After connecting an Outlook work account you can separately authorize Graph sending. BloodMail checks the account address before enabling that route. HEY uses the official HEY CLI and its browser login. A different active CLI identity blocks access to a linked mailbox.

The IMAP and JMAP forms use a graphical pinentry prompt and Secret Service via `secret-tool`. For IMAP, enter your address and press Alt+S for suggested servers. Check their names before entering a password. IMAP and SMTP use the same login. Leave the outgoing server blank to receive mail only. For JMAP, enter an email address for discovery or provide a trusted HTTPS session URL. Choose Auto, Password or Token. A mail-only account appears as read only. A disconnected account retains its nonsecret profile and cached mail. Gmail, IMAP, JMAP, Outlook and Microsoft 365 support multiple profiles. HEY uses the account in its CLI.

For provider setup, follow [Gmail](gmail/README.md), [IMAP and SMTP](imap/README.md), or [Graph, JMAP and HEY](providers/README.md). For example, after creating a Gmail desktop client, run these commands from this directory.

```sh
./run-linux gmail setup /absolute/path/client.json
./run-linux gmail login
./run-linux sync gmail:you@example.com
./run-linux
```

Use your actual address. For other providers use `./run-linux sync imap`, `sync graph`, `sync jmap` or `sync hey`. In the unified inbox F5 checks connected mailboxes in turn. Accounts can enable automatic checks. The app remembers this choice, the sidebar, plain-text mode and reader zoom for each cache. Set `BLOODMAIL_AUTO_SYNC=1` to start with checks enabled. Set `BLOODMAIL_NOTIFICATIONS=0` to disable new mail counts.

**Archive, trash, restore, read and star commands change connected mailboxes** on Gmail, Graph, JMAP, Outlook and IMAP. Use X to select multiple messages, Shift+Up or Shift+Down to extend or shrink a range, or open message actions with right-click or Shift+F10. Middle-click archives supported rows. Ctrl+K includes Mark these read for loaded rows. Read and star changes appear immediately. A refusal reverts the indicator. After acceptance, a matching refresh or a one-minute timeout ends protection against stale results. Z undoes the last local change or a reversible server action. IMAP folder moves change identifiers and have no server undo. HEY supports read, unread, trash, restore and spam. Graph moves spam to Junk. IMAP and Outlook can move mail to server junk folders. These moves do not guarantee spam training. Mail snoozes stay local. Demo mail stays offline. Press M for explicit actions on one message. Refresh accepts server flags except where a local change is pending. Complete Graph and JMAP refreshes retire missing cache rows. IMAP and Outlook do the same within a confirmed complete folder. Searches, pending changes and local drafts are protected. Press V for Gmail labels or to move a message in IMAP or Outlook. With one mailbox selected, enter a query with / and use Ctrl+Enter to search the server. Ordinary typing searches the cache. For Gmail, choose Load more or press Ctrl+Enter again to fetch the next page of 25 results.

Choose Reader for a narrow text column, Original for supported sender colors, alignment and table layouts, or Plain text for the alternative body. Scripts and external stylesheets stay inactive. Large HTML messages open in plain text when available. Select Show formatting anyway to expand one message. Preferences also lets you change the default. The native renderer still limits complex documents to 512 blocks and 480,000 markup bytes. Use Ctrl+=, Ctrl+- and Ctrl+0 to adjust or reset message zoom. N and P move within a thread.

Local image attachments can show thumbnails in the reader. Gmail, JMAP and IMAP messages can show file types from cached attachment details. By default, opening a message keeps remote pictures blocked. In Settings → Reading, choose Remote images to load them automatically when you open an email. Loading pictures may tell the sender that you opened the message. Plain text, spam and trash skip automatic loading. When these details are missing, select Show picture previews to request the list. Selecting a supported picture tile loads that image. Left and Right step through the current message’s pictures, including remote destinations when available. Crossing into remote pictures shows the destinations for approval. Use + or − to zoom, 0 to fit and Esc to return. HEY attachment downloads stay in HEY.

Open in another app creates a private copy and passes it to the desktop’s default application. BloodMail checks file content before opening common images, PDF, UTF-8 or BOM-marked UTF-16 text, Markdown, CSV, TSV, JSON, audio, video and supported Office documents. It refuses active content, spreadsheet formulas, Office macros and external relationships. Some PDFs and Office documents use structures outside the conservative checks. Save those files to Downloads if you need to inspect them separately.

In the message body, Shift+Left and Shift+Right extend a selection across paragraphs. Ctrl+A selects the whole body. Ctrl+S saves locally. Alt+D opens the draft in its own window. A private recovery file records changed drafts about once a second. If the editor exits unexpectedly, check Drafts on the next launch. Discard drops the new edits and keeps any earlier saved copy. Alt+F opens paragraph styles and the per-account signature. Ctrl+B applies bold to a paragraph. Formatted messages include a plain text alternative. HEY supports plain text only.

Ctrl+Shift+S saves online from the main window for Gmail, Graph, JMAP, IMAP, Outlook and compatible HEY CLI versions. On IMAP and Outlook, a new copy is appended before any cleanup. If the server cannot confirm its ID or safely remove the previous copy, check Drafts before retrying. HEY replies stay in the original topic. The HEY CLI accepts the body and supported files for replies and chooses the recipients and subject. Save changes to a synced HEY draft here, then send it from HEY. SMTP may leave the earlier draft in place when cleanup cannot be confirmed. Support for attachments varies by provider. Open Drafts and refresh to retrieve remote drafts. Some drafts with mixed text formatting, quoted replies, web links or simple tables offer a reviewed plain-text copy. Check the expanded URLs and table columns before choosing Edit plain-text copy (Ctrl+Enter). The original stays in the provider. This also works for supported HTML-only IMAP and JMAP drafts. If files are attached, wait for restoration to finish before editing. Retry a failed download or close the dialog to keep the original unchanged. Drafts with unsupported attachments or markup remain read-only to protect their content. Alt+P opens the recipient picker. Type to filter, use the arrow keys to select a contact and press Enter to add them. Alt+1, Alt+2 and Alt+3 target To, Cc and Bcc. Escape returns to the draft. Open Accounts → Contacts to manage local contacts or import vCards. For an IMAP profile, CardDAV discovery requires separate approval and stays on the configured host. Suggestions use contacts and prior correspondence from the selected account.

Ctrl+O opens the attachment picker. On Wayland, drop local files into the composer or paste copied files into the message body. Pasting a PNG, JPEG or WebP image saves a private copy for the draft. Plain text still pastes as text. Drafts store paths, so the file content at send time is what gets shared. Review the listed paths and keep the files in place until delivery. The picker allows 32 files totaling 20 MiB. Providers may impose smaller limits. HEY uploads require a CLI with attachment support. Enter splits a paragraph at the selection, Ctrl+J joins it to the previous paragraph and Alt+Up or Alt+Down changes lines. Ctrl+Enter opens review. Check the sender, recipients and content, then confirm to schedule delivery. The review screen sets the undo delay from zero to 60 seconds, with a default of ten. Alt+Z cancels the most recent queued message before delivery starts. Closing the window does not cancel a confirmed send. A separate worker handles delivery and the app checks the result on reopening. Logging out or shutting down can interrupt the worker. After an ambiguous failure, check the provider before retrying. The app never automatically retries delivery.

The [optional assistant](assistant/README.md) supports Codex, Claude, OpenCode and a compatible Omarchy default. Submitting a question shares the selected message and conversation with an external CLI. Automatic calendar checks have separate consent. Use Alt+D on the latest suggested reply to review the sending identity, recipients, quoted text and attachments. Edit draft opens the full composer. Send email uses the usual delivery delay and Undo settings. Chat records are private plaintext files in the data directory. /history displays prior chats and /clear starts a new one while retaining old conversations.

## Omarchy text size

BloodMail follows `[font]` in `$XDG_CONFIG_HOME/omarchy/shell.toml` or `~/.config/omarchy/shell.toml`. Changes apply while the window is open. The desktop default is 14 points. Values from 8 through 32 scale the whole interface. The family applies to shortcut keys, times and conversation counts. The reader’s own zoom remains independent.

```toml
[font]
base-size = 16
family = "DejaVu Sans Mono"
```

## Small displays

When every connected Wayland output measures under 600 logical pixels on its shorter side, BloodMail shows one pane in either orientation. Tap the mailbox name to choose a folder. Search includes Clear and Cancel. Menu opens account switching, calendar and preferences. Refresh, Calendar and Compose stay along the bottom of the list. Swipe right on a conversation to change its read state, swipe left to trash it or hold to select. Use the selection toolbar to archive, trash, mark read or unread, or star conversations. Swipe right from the left edge of the reader to return to the list. Connecting a larger monitor restores the desktop controls. A narrow window alone keeps the desktop layout.

## Finding mail and changing preferences

Select a Gmail account and choose **Browse labels…** in the sidebar. Shift+F5 refreshes the label list. Use the plus or minus button beside a parent label to hide or reveal its children. Selecting the name opens cached mail. F5 refreshes that label from Gmail. Press V to open **Move to**. Type to filter, use ↑ and ↓ to highlight a destination, and press Enter to review. Ctrl+Enter confirms. Ctrl+N creates a label, Ctrl+O opens its options, and Ctrl+L opens the Gmail label picker. Add keeps the current labels, while Move removes Inbox and the current custom label after confirmation. Alt+1 through Alt+9 review the first nine destinations.

Move, Browse labels and search share the Gmail label list saved for each account. Move uses the saved list immediately, including an empty list. After five minutes, the next visit queues a refresh for when the picker closes and the mailbox worker is free. Ctrl+R in Move or Shift+F5 in the mailbox refreshes it on demand. Creating, renaming or deleting a label updates or invalidates the list.

Press Ctrl+Shift+L on a custom Gmail label or supported IMAP or Outlook folder to see its options. In **Move to**, highlight a label and press Ctrl+O. Review the account and name before confirming deletion. Removing a Gmail label also removes its sublabels and leaves the messages in place.

Use Settings → Monitor labels to watch unread counts per account. The first poll sets a baseline. Later increases appear in the app when notifications are enabled.

Find a label by name with `in:Receipts`, `in:Receipts/Hotel` or `in:"Team projects"`. Cached search uses the label names fetched by Browse labels, Shift+F5 or Move. It also accepts quoted phrases, exclusions and OR. Try `from:alex has:attachment -subject:"old copy"` or `on:2026-12-23`. Attachment matches depend on cached provider metadata. Refresh older mail before relying on that filter.

Press / and type to filter cached mail. Enter searches the selected account on its server. In All accounts, Enter sends the query to each connected provider. When offline, Enter opens the selected cached result. Use Ctrl+Enter again to load the next page or retry a failed mailbox. Successful results stay visible while another account retries. The default page size is 50. Choose 10–500 in Preferences. Large pages use several smaller requests. Server search operators vary by provider.

BloodMail remembers the last selected account. Automatic refresh starts off. When enabled it defaults to two minutes, with checks staggered across accounts at least 15 seconds apart. While the app is open, automatic refresh checks up to 50 unread inbox messages per account for notifications before the full refresh. The first check establishes a baseline. A failed refresh may leave a notified message unavailable in the reader.

A successful JMAP sync also refreshes folder roles. A read-only mailbox keeps local actions available and hides provider changes. BloodMail uses explicit server roles first, then checks common top-level names such as All Mail for Archive.

With automatic refresh on, up to 16 connected IMAP, Outlook and JMAP accounts listen for inbox changes while BloodMail is open. IMAP and Outlook use IDLE. JMAP uses the server’s event stream and checks for changes after connecting. A change can trigger a check before the scheduled refresh, even if notifications are off. Timed checks continue when a server lacks push support or a connection drops. Other accounts use scheduled checks.

Press F6 to focus the desktop mailbox sidebar. Up and Down open the previous or next mailbox. Left and Right collapse or expand a folder and navigate between parent and child. Home and End jump to the first or last visible row. Tab leaves the tree. Shift+F10 opens the focused label or folder menu. Nested Gmail labels can appear under a parent that has no label of its own. Its menu allows label creation.

Ctrl+, opens Preferences. Ctrl+1 through Ctrl+4 select Reading, Mail, Assistant and About. F1 opens the shortcut guide. In Mail, Alt+G opens Google client setup and Alt+P expands the browser sign-in port controls. Choose Omarchy for the current desktop palette, System for the desktop light or dark preference, or a fixed Light or Dark theme. Reader size, plain text, sidebar visibility and undo time are saved locally.

## Reading and replying

With automatic checks enabled in Accounts, opening a Gmail conversation also checks for missing replies in the background. Each open can add up to six missing messages. BloodMail preserves local changes and keeps draft replies separate. The regular account check catches up the inbox. In Reader mode, short newsletter labels use quieter text and section spacing. Illustrated mail uses a light background for transparent logos. If an automatic image request fails, reopen the message to retry missing pictures or use Retry image on an individual picture.

Opening a Gmail conversation checks for draft snippets in that thread. Alt+D opens the first saved draft for editing. BloodMail retrieves the full draft and checks that it still belongs to the same mailbox and conversation before editing it.

In Drafts, click a message to preview it. Press Enter, O or C to edit it. Escape prompts for unsaved changes. Tab or Shift+Tab moves between Save draft, Discard and Cancel. Enter activates the selected action.

The inbox shows short local dates and the reader shows local time for recognized timestamps. Open Details to inspect the original date and full sender address. Use the copy controls to copy individual values.

On narrow screens, replies start with the original message folded. Show original and Hide original change the view. Exclude or Alt+Q changes whether the quote goes into the reply. To check a shortened recipient, click the address or press Left from the empty To field to focus the last address.

BloodMail inserts your signature as written. Include a separator in the signature itself if you want one.

The composer wraps long paragraphs without inserting line breaks. Paste multiple paragraphs with Ctrl+V and undo the paste with Ctrl+Z. The reader draws supported emphasis, lists, quotes and tables natively. Complex layouts may fall back to plain text.

Automatic calendar suggestions are off by default. In Preferences, Allow sharing authorizes sending the sender, subject and body of eligible mail to the named agent when you open it. Up to two checks can run at once. Further eligible messages wait in a queue. This can spend tokens. The app skips messages over 60 days old, known mailing lists and likely automated mail. Filtering is heuristic. Switch sharing off before changing the selected agent or model and enable it again to authorize the new selection.

Use X to check up to 20 messages in one mailbox and Alt+G to review them before sharing with the assistant. Sharing includes message bodies and chat history and excludes attached files.

In a message assistant chat, Alt+E prepares an event request. Review the request before sharing with Ctrl+Enter. Use Alt+E on a returned suggestion to review the calendar form. Saving the event is a separate step. Stop interrupts a running assistant process. Use `/history` to reopen previous chats. Type /, use the arrows to choose a local command and press Enter. Escape stops a running assistant.

See the [command-line guide](cli/README.md) for previews and confirmation requirements.

In the attachment panel, Preview inline images lists matching image attachments in message order. Choose Load image for each preview. J and K open adjacent messages. Shift+J and Shift+K scroll the reader. N and P move through a conversation. S stars the open member. E and D act on the row in the original folder. Use L to review links before opening them and B to view a supported Gmail or HEY message on the web. Choose Images… or press Alt+I to review message pictures. Review image opens the matching entry directly in the message’s picture list. Embedded raster data is decoded locally. Ctrl+Enter approves just the selected remote picture. Load all listed pictures approves the remaining destinations. Ctrl+S saves the displayed pixels as a PNG and Ctrl+O opens a private PNG copy with the desktop viewer. Both work without another download. Previews are limited to 1024 pixels per edge. Escape returns to the reader with approved pictures in place. Changing messages clears those images. Loading can reveal your IP address and that you opened the email. Shift+B opens the current Gmail search in a browser. Alt+U shows unsubscribe options from the message headers. Email requests open a draft for review. A confirmed one-click request contacts the list directly.

In Compose, Alt+S opens the sender and Reply-To fields. Ctrl+R there fetches Gmail aliases or JMAP sending identities. Replies use known identities for this mailbox to choose the receiving address and exclude your own addresses from Reply all. Review removes repeated recipients from To, Cc and Bcc in that order. Alt+Q toggles quoted history. Alt+G opens the draft assistant. Sharing sends the subject, typed body and chat to the chosen CLI. Review suggested edits before replacing the subject and body.

In Accounts, choose a mailbox and press N to customize its name. The mailbox name is private. On IMAP and Outlook, the separate sender name appears beside your address in outgoing mail. Clearing either field restores its default.

In Accounts, choose the mailbox name for settings. Disconnect keeps the local cache. Google grant revocation may affect apps using the same OAuth project. HEY signs out the shared CLI. Google contacts require separate consent.

## Signatures

To change just this message, click the signature or quoted history below your reply and edit it directly. Editing the text of a formatted signature replaces its formatting for this message. Alt+Q hides or restores the quoted history.

Press Alt+F in Compose to edit the sending account’s signature. Enter adds a line. Ctrl+O opens a local HTML or image file and Ctrl+S saves the signature. Imported formatting uses supported text styles and links. External image URLs and active content are discarded. Review the plain text alternative separately. Choose Omit from this message to leave the saved account preference unchanged. HEY uses plain text.

## Invitation replies

With one invitation open in Attachments, use Alt+R to review an email reply. For forwarded IMAP, Outlook, Microsoft 365 or JMAP invitations, first check the sending address and the organizer. Continuing with Ctrl+Enter opens the response choices. Alt+1, Alt+2 and Alt+3 choose Yes, Maybe and No. Ctrl+Enter confirms the selected response. Replying shares your address with the organizer.

In a Gmail message, open Attachments and choose Find event in Google Calendar. BloodMail looks for the invitation in the matching primary calendar even when the event is outside the current view. Review the organizer, guest address and event time. For repeating meetings, check whether the review names one occurrence or the entire series. Confirming a response can notify the organizer. An email-only reply cannot confirm attendance in Google Calendar.

For recognized conference links, Join opens a review of the destination before your browser opens.

For eligible IMAP, Outlook, Graph and JMAP invitations, open Attachments and choose Respond by email. For a single invitation, Alt+R opens the review. Alt+1 selects Yes, Alt+2 selects Maybe and Alt+3 selects No. Check the organizer and the invited address. **Ctrl+Enter sends the response.** If delivery is unconfirmed, BloodMail blocks repeat submission. Check Sent before taking any further action.

A connected Google primary calendar can be selected as the private copy destination for a mailbox. Saving the copy is a separate step after a confirmed reply. If that step fails, use the calendar-only action without sending another email. Cancellations can remove a saved copy without replying.

## Calendar views and sources

Press Alt+C for the agenda. Select the date range to jump to a date. Day, Week and Month open the calendar grid. New event opens the editor directly. Enter starts a new line in Description and Ctrl+Enter saves the event.

Open Settings in the agenda to choose visible calendars, colors and a default destination. Connect a CalDAV calendar accepts an HTTPS calendar collection address. Enter a username and use the password prompt to save credentials in Secret Service. For a supported IMAP or iCloud mailbox, Discover calendars asks before reusing that mailbox login. Removing a source disconnects it locally and leaves the server calendar intact.

Open an event to see its full date range, organizer and guest responses when provided. Join meeting opens the meeting link. You can also copy the link, copy a location, open an address in Google Maps or follow a validated link back to the provider. Maps receives the address only when you choose that action.

Reminders opens the reminder inbox. Snooze and dismissal survive a restart. BloodMail must be running for its Google reminders. BloodCal has separate notification settings.

## Google Calendar

Choose Accounts → Google Calendar to connect a primary calendar. Enter the matching Google address and, if needed, a desktop OAuth client file. The browser asks separately for calendar access. Gmail and Google Calendar require `secret-tool`, a desktop D-Bus session and an unlocked Secret Service keyring to save credentials or refresh tokens. If saving fails, check the session bus and unlock the keyring. Existing private-file credentials remain readable and migrate on the next successful save. Disconnecting removes the local grant. Check Google’s account permissions if revocation fails.

In calendar settings, choose a default writable destination for new events. A Google event can use the calendar default reminders, no reminder, or a custom time up to four weeks in advance. When editing, Keep current preserves advanced policies.

Select a connected Google primary calendar when creating a one-off or recurring event. Check the date and recurrence scope before confirming a deletion. When editing a Google event you organize, review the guest list and choose whether Google should notify attendees. Use the arrow keys and Enter to choose a contact suggestion. Check the account before confirming an RSVP. A changed event or conflicting invitation needs another review. A fixed offset alone cannot establish the local time on a different date, so some date edits require a named time zone.

## Mailboxes and diagnostics

Shift+F5 refreshes available folders for supported accounts. Choose a folder and press F5 to fetch its messages. In Gmail, V opens Move to, Ctrl+N creates a label, and Ctrl+R refreshes the list. In IMAP and Outlook, Ctrl+Shift+N creates a folder. Press M twice to review move destinations for the current message.

Use Accounts → Notification settings to turn off alerts or opt into previews. Accounts → About shows a diagnostic report you can review before copying. Checking for updates contacts the public GitHub releases endpoint. Automatic checks start disabled. Source installs link to the release page. Linux installations with a pinned update key can download a verified package after approval and install it on a clean exit or restart. An open detached window defers installation until a later launch. See [signed releases](RELEASES.md).

Use `bloodmail cli --help` for cache commands. For example, `bloodmail cli accounts list --json` lists accounts found in local mail. Close the main app before accessing its locked cache.

After SMTP accepts a message, BloodMail tries to save a copy to the IMAP Sent folder. If that copy fails, the message is still sent. Do not resend it.

In the calendar grid, U can undo an eligible local event edit. A change to a reminder, recurrence or remote event does not offer this undo.

## Local backend

Run `bloodmail cli serve` for a persistent JSON-RPC connection or `printf '{}\n' | bloodmail cli call system.info --json` for the method inventory. Use trusted input. Direct backend calls can read files, update accounts, and send mail. See [CLI behavior, tests and limits](cli/PARITY.md).

## Validate

Set `TMPDIR` to a private, disk-backed directory and run `./tests/regression "$TMPDIR/bloodmail-screens"`. Tests require a working headless Sway EGL backend, grim, wtype, OpenSSL and Python. The suite uses synthetic messages, mock programs and loopback peers. It runs native tests in the staged renderer build. Running the root package tests directly skips the required native compiler flags.

The [screen harness](tests/screen) accepts `DATA=demo`, `empty`, `extreme`, `invite`, `rich`, `detach`, `cloud`, `mailto` and `mock`. For example, run `DATA=extreme MODE=375x650 ./tests/screen "$TMPDIR/reader.png" Return` to check a narrow reader.

## Credits

Based on the workflows of [Omamail](https://github.com/huacnlee/omamail) by Jason Lee (huacnlee) and contributors. The upstream MIT license is in [the repository root](../LICENSE). The [suite sync script](sync-suite) pins BloodCal theme and renderer sources. See [BloodCal license](LICENSE-BloodCal) and [renderer license](graphics/LICENSE).
