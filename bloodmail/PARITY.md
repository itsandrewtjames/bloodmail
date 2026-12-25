# Omamail workflow audit

Reference revision `bb6168b` of [Omamail](../README.md), with its [keyboard guide](../docs/KEYS.md) and [mailbox guide](../docs/MAILBOXES.md). This audit covers the Linux Blood app in this directory. Provider tests are synthetic. Full parity is open.

| Area | Working in this build | Remaining work |
| --- | --- | --- |
| Accounts | Gmail OAuth and account choice, Graph device sign-in, HEY CLI, JMAP token, IMAP and SMTP TLS | Graphical sign-in, independent profiles for every provider, keyring support for all secrets, live validation |
| Inbox | Folder rail, account switch, thread grouping, paging, keyboard and mouse navigation, unread state, bulk selection | Smooth list scrolling, full provider folder and label management, incremental reconciliation, scale beyond the bounded cache |
| Search | Cached text across folders, from, to, subject, in, read and star filters, Gmail search CLI | Server search in the UI, richer syntax, Unicode case folding |
| Triage | Local archive, trash, read, star, spam, one-hour snooze and undo. Explicit server actions for Gmail, Graph, JMAP and IMAP | Provider-backed undo, bulk server actions, configurable snooze and durable offline replay |
| Reader | Plain text, threaded view, zoom, remote content blocked | Safe formatted HTML, controlled remote images, persistent zoom and full link handling |
| Composer | Reply, reply all, forward, Cc, Bcc, line editing, local drafts, review, delayed delivery and cancellation | Continuous multiline editor, contact completion, rich text, detached windows, provider draft reconciliation and recovery after app exit |
| Attachments | List and save from EML, Maildir, IMAP and Gmail, invitation details, outgoing Gmail, SMTP, JMAP and Graph files | Graph, JMAP and HEY downloads, HEY uploads, inline previews and full invitation handling |
| Calendar | BloodCal agenda, join links, month browser, local timed event creation and editing, confirmed RSVP command for supported Google events | Verify RSVP with a live account, match invitation files directly to events, support guest lists, recurrence, all-day and remote editing |
| Assistant | Explicit sharing, Codex and Claude CLI, per-message follow-ups and proposed replies for review | OpenCode, system default and model selection, durable chat history and management commands |
| Desktop | Optional mailto advertisement, launcher, Papercraft icon, count notifications, compact windows, live palette | Omarchy bar widget, reversible default-client and hotkey settings, global font sizing, platform builds and updater |

## UI review

| Before | After | Why |
| --- | --- | --- |
| Compact windows hid folders | Folders opens navigation, account setup, commands and calendar | Mouse users can reach other mailboxes at narrow widths |
| A single sender looked like a dropdown | Static sender or offline draft label, with switching for multiple accounts | Avoids suggesting a choice that does nothing |
| The month grid had left-aligned dates and centered selection | Weekday labels and day cells share centered alignment | Keeps the grid stable across selections |
| The test reader displayed boxes for Japanese text | Measurement and rendering use Noto Sans CJK when available | The stress fixture now displays the original subject |
| Send review could clip long recipient lists | Scrollable review includes sender, To, Cc, Bcc and full body | Users can inspect what they are sending |
| Invitation preview exposed raw ICS timestamps | Human-readable dates and times with zone and participant labels | Makes the invite easier to scan |
| Empty inbox offered no setup route | Setup button and local import instructions | Makes the first action discoverable |

The screen harness exercises 375-pixel, 480-pixel, desktop and 2× layouts. Physical devices, screen readers, production mailboxes and complete keyboard equivalence remain unverified.
