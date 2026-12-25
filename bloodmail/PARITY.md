# Omamail workflow audit

Reference revision `bb6168b` of [Omamail](../README.md), with its [keyboard guide](../docs/KEYS.md) and [mailbox guide](../docs/MAILBOXES.md). This audit covers the Linux Blood app in this directory. Provider tests are synthetic. Full parity is open. See the [source comparison and acceptance checks](WORKFLOWS.md).

| Area | Working in this build | Remaining work |
| --- | --- | --- |
| Accounts | Gmail, Graph and Outlook sign-in, Gmail account choice, HEY CLI login, JMAP and IMAP/SMTP keyring forms, IMAP presets and receive-only setup | Live sign-in verification, independent profiles for every provider, keyring support for all secrets |
| Inbox | Folder rail, account switch, thread grouping, continuous scrolling, keyboard and mouse navigation, unread state, range selection, Gmail label creation, provider folders, per-flag refresh | Folder reconciliation, collapsible hierarchy, incremental reconciliation, scale beyond the bounded cache |
| Search | Cached text across folders, from, to, subject, in, read and star filters, provider-specific server search | Paging beyond provider limits, richer syntax, Unicode case folding |
| Triage | Bulk server changes with partial results, reversible server actions across restarts, reviewed IMAP folder moves, provider-specific spam moves and one-hour snooze | IMAP move identity, spam feedback, configurable snooze and durable offline replay |
| Reader | Native rendering of HTML structure, plain text, thread navigation, saved zoom, explicit remote image loading, link review, unsubscribe options and Gmail/HEY web links | Inline emphasis, complex tables, inline images and full link handling |
| Composer | Reply, reply all, forward, Cc, Bcc, paragraph editing, Gmail aliases, Reply-To, quoted history, local, Google and CardDAV contacts, vCard import, recipient picker, local and online drafts, detached composer, paragraph styles, signatures, recovery, review, configurable delayed delivery and cancellation | Soft wrapping during editing, inline formatting, conflict resolution, attachment recovery and failure handling after interrupted delivery |
| Attachments | Preview raster images, stage selected forward files, list and save from EML, Maildir, IMAP, Gmail, Graph and JMAP, reviewed RSVP for matching Google invitations, outgoing Gmail, SMTP, JMAP and Graph files | Graph reference and item attachments, HEY downloads and uploads, inline images and full invitation handling |
| Calendar | BloodCal source filters, recent reminders, agenda, join links, day, week and month views, timed and all-day creation, recurrence scopes, editing and confirmed deletion, confirmed RSVP command for supported Google events | Verify RSVP with a live account, verify invitation UIDs, support guest lists, verify remote editing and changing all-day status |
| Assistant | Explicit sharing, Codex, Claude, OpenCode and compatible Omarchy default, model selection, persistent message and draft chats, local commands and proposed replies for review | Live CLI compatibility and cancellation |
| Desktop | Optional mailto advertisement, launcher, Papercraft icon, notification settings, redacted diagnostics, opt-in release checks, compact windows, live palette, optional Omarchy widget and reversible defaults | Live shell validation, global font sizing, platform builds and installer updates |

## Linux validation notes

Headless Sway with synthetic accounts verified selection by Shift-click, the right-click menu, saved sender alias and Reply-To, leaving the draft assistant without changing two paragraphs, and sign-out followed by restart with cached mail and blocked archive. A fake browser recorded the reviewed unsubscribe URL. The email option saved an unsent draft. Isolated provider tests used fake network transports. No live delivery or real credential revocation is covered by these checks.

The follow-up checks used a temporary Sway session and the native EGL renderer. With 80 conversations, wheel input moved the list independently and End selected the final row. Keyboard input into a new Gmail label created the expected two-word name. The Graph fixture selected a custom folder by its stable ID. HEY refreshed Feed without losing the label index. IMAP move confirmation adopted the returned destination ID. Cancelling preserved the original. Account tests verified that a receive-only IMAP profile had no SMTP variables.

## UI review

| Before | After | Why |
| --- | --- | --- |
| Week view shared a narrow form width | Week expands to 1020 pixels with three-day paging at compact sizes | More room for overlapping meetings |
| Modifier clicks behaved like plain clicks | Wayland passes button and modifier details to the list | Ranges and right-click actions work without opening an email |
| Writing covered the mailbox | Alt+D opens a separate draft window | The inbox stays available for reference |
| Undo time was fixed | The review screen adjusts the delay | The sender sees the cancellation window before confirming |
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
| The inbox required manual paging | Wheel scrolling renders the visible rows, with Page Up and Page Down for the keyboard | The reader can stay on one message while browsing the list |
| New labels opened with no typing target | Focus starts in the name field | The first keystroke belongs to the new label |

The screen harness exercises 375-pixel, 480-pixel, desktop and 2× layouts. Physical devices, screen readers, production mailboxes and complete keyboard equivalence remain unverified.
