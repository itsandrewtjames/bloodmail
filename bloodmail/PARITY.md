# Omamail workflow audit

Reference revision `bb6168b` of [Omamail](../README.md), with its [keyboard guide](../docs/KEYS.md) and [mailbox guide](../docs/MAILBOXES.md). This audit covers the Linux Blood app in this directory. Provider tests are synthetic. Full parity is open.

| Area | Working in this build | Remaining work |
| --- | --- | --- |
| Accounts | Gmail and Graph sign-in dialogs, Gmail account choice, HEY CLI, JMAP token, IMAP and SMTP TLS | Live sign-in verification, independent profiles for every provider, keyring support for all secrets |
| Inbox | Folder rail, account switch, thread grouping, paging, keyboard and mouse navigation, unread state, range selection, Gmail label changes, per-flag refresh | Smooth list scrolling, full provider folder and label management, incremental reconciliation, scale beyond the bounded cache |
| Search | Cached text across folders, from, to, subject, in, read and star filters, Gmail server search from the UI | Server search on other providers, richer syntax, Unicode case folding |
| Triage | Local archive, trash, read, star, spam, one-hour snooze and undo. Explicit server actions for Gmail, Graph, JMAP and IMAP | Provider-backed undo, bulk server actions, configurable snooze and durable offline replay |
| Reader | Native rendering of HTML structure, plain text, thread navigation, saved zoom, blocked remote content | Inline emphasis, complex tables, controlled remote images and full link handling |
| Composer | Reply, reply all, forward, Cc, Bcc, paragraph editing, account-scoped completion, Gmail and local drafts, review, delayed delivery and cancellation | Soft wrapping during editing, directory contacts, rich text, detached windows, draft sync outside Gmail, conflict resolution and recovery after app exit |
| Attachments | List and save from EML, Maildir, IMAP, Gmail, Graph and JMAP, invitation details, outgoing Gmail, SMTP, JMAP and Graph files | Graph reference and item attachments, HEY downloads and uploads, inline previews and full invitation handling |
| Calendar | BloodCal agenda, join links, month browser, local timed event creation and editing, confirmed RSVP command for supported Google events | Verify RSVP with a live account, match invitation files directly to events, support guest lists, recurrence, all-day and remote editing |
| Assistant | Explicit sharing, Codex and Claude CLI, persistent per-message chats, local commands and proposed replies for review | OpenCode, system default and model selection |
| Desktop | Optional mailto advertisement, launcher, Papercraft icon, count notifications, compact windows, live palette, optional Omarchy widget and reversible defaults | Live shell validation, global font sizing, platform builds and updater |

## UI review

| Before | After | Why |
| --- | --- | --- |
| Composer showed one line with paging controls | Paragraphs share a scrollable writing area | Writers can see adjacent lines without changing screens |
| Help mixed commands into a block of prose | A two-column list groups shortcuts by context | Narrow windows keep keys beside their actions |
| Accounts displayed internal provider names | The dialog separates sign-in from refresh and uses provider names | Users can see what each action does |
| Compact windows hid folders | Folders opens navigation, account setup, commands and calendar | Mouse users can reach other mailboxes at narrow widths |
| A single sender looked like a dropdown | Static sender or offline draft label, with switching for multiple accounts | Avoids suggesting a choice that does nothing |
| The month grid had left-aligned dates and centered selection | Weekday labels and day cells share centered alignment | Keeps the grid stable across selections |
| The test reader displayed boxes for Japanese text | Measurement and rendering use Noto Sans CJK when available | The stress fixture now displays the original subject |
| Send review could clip long recipient lists | Scrollable review includes sender, To, Cc, Bcc and full body | Users can inspect what they are sending |
| Invitation preview exposed raw ICS timestamps | Human-readable dates and times with zone and participant labels | Makes the invite easier to scan |
| Empty inbox offered no setup route | Setup button and local import instructions | Makes the first action discoverable |

The screen harness exercises 375-pixel, 480-pixel, desktop and 2× layouts. Physical devices, screen readers, production mailboxes and complete keyboard equivalence remain unverified.
