# Omamail workflow audit

Reference revision `bb6168b` of [Omamail](../README.md), with its [keyboard guide](../docs/KEYS.md) and [mailbox guide](../docs/MAILBOXES.md). This audit covers the Linux Blood app in this directory. Provider tests are synthetic. Full parity is open. See the [source comparison and acceptance checks](WORKFLOWS.md).

| Area | Working in this build | Remaining work |
| --- | --- | --- |
| Accounts | Gmail, Graph and Outlook sign-in, optional Graph sending for Outlook work accounts, Gmail account choice, bound HEY CLI login, JMAP and IMAP/SMTP keyring forms, IMAP presets, custom mailbox names, sender display names and receive-only setup | Live sign-in verification and HEY CLI storage checks |
| Inbox | Collapsible provider folders, unified refresh, chronological ordering, provider-specific thread grouping, continuous scrolling, keyboard and mouse navigation, unread state, range selection, Gmail label trees, folder management and per-account unread monitoring, per-flag refresh, IMAP and Outlook IDLE, JMAP event streams and scheduled fallback | Large live mailboxes, interrupted refreshes and scale beyond the bounded cache |
| Search | Cached text across folders, Unicode phrases, OR, exclusions, sender, recipient, date, attachment and folder filters, provider-specific server search and unified continuation pages for Gmail, Graph, JMAP, IMAP, Outlook and HEY | Missing provider metadata and server predicate equivalence |
| Triage | Bulk server changes with partial results, reversible server actions across restarts, reviewed Gmail and IMAP moves, IMAP destination UID reconciliation, provider-specific spam moves, JMAP folder and read-only checks and one-hour snooze | Verify move and spam behavior on live servers with differing capabilities |
| Reader | Native rendering of headings, inline styles, lists, quotes and simple tables, sender-aligned grids, bidirectional text and bounded sender styles, plain-text fallback for heavy messages, independent message and conversation navigation, saved zoom, explicit remote image loading, link review, unsubscribe options and Gmail/HEY web links | Pointer selection across directional boundaries, complex tables and unsupported sender CSS |
| Composer | Reply, reply all, forward, per-message signature and quote editing, Cc, Bcc, selection across soft wraps, live pointer and keyboard selection across paragraphs, multiline paste and undo, Gmail aliases, JMAP sending identities, Reply-To, quoted history, local, Google and CardDAV contacts, vCard import, recipient picker, local and online drafts, detached composer, paragraph styles, signatures, recovery, review, configurable delayed delivery, SMTP Sent filing and cancellation | Conflict resolution, interruption recovery with real providers |
| Attachments | Paste images and local files, accept Wayland file drops, show local thumbnails, explicitly request remote pictures, preview raster images and referenced inline attachments in a gallery, stage selected forward files, list and save from EML, Maildir, IMAP, Gmail, Graph and JMAP, reviewed Google RSVP, conference links and explicitly confirmed Gmail email-only responses, outgoing Gmail, SMTP, JMAP, Graph and compatible HEY CLI files | Graph references, restricted file formats and external viewer compatibility |
| Calendar | BloodCal source filters, recent reminders, agenda, join links, day, week and month views, timed and all-day creation, recurrence scopes, editing, slot selection, resizing, dragging and guarded undo of simple local edits and confirmed deletion, Google calendar discovery, Microsoft consent, CalDAV sources, timed and all-day edits, recurrence, invitations, guest editing, Microsoft attendees, meeting and map actions, multi-day summaries, reminder actions and Google undo | Zone and recurrence edge cases, provider-specific write limits and live RSVP |
| Assistant | Explicit sharing, Codex, Claude, OpenCode and compatible Omarchy default, model selection, persistent message and draft chats, editable queued follow-ups, local commands, process cancellation, saved reply and event proposals, recipient review, delayed delivery and two concurrent opt-in calendar checks | Live CLI compatibility and long-running sessions |
| Desktop | Optional mailto advertisement, launcher, Papercraft icon, notification settings, redacted diagnostics, opt-in release checks, compact windows, Omarchy, System, Light and Dark themes, optional Omarchy widget, IME, phone navigation and reversible defaults | Live shell validation, additional platform builds and production release signing |

## Linux validation notes

- The Linux ARM64 sidebar build passed 338 native app tests. F6 focuses the selected mailbox. Up and Down move through visible folders, Left and Right navigate the tree, Home and End jump to the edges, and Tab leaves it. The private Wayland test compared mailbox titles and message selection before and after focus moved. Native tests cover creating a Gmail label under a missing parent and restoring the previous dialog.
- An isolated Linux ARM64 build accepted synthetic calls for all 207 methods in the fork's backend API. The [CLI audit](cli/PARITY.md) distinguishes this check from the 97 upstream examples. Tests now cover Gmail draft deletion after replacement, Google invitation import and stale sequence refusal, upload storage and cleanup, cached profile isolation, and cancellation of queued messages. HEY login checks once more for a completed response if the process exits between polls.
- The mixed-direction build passed 335 native app tests. `graphics/test-bidi` checks the rendered glyphs, mirrored brackets, font fallback and wrapping. `tests/direction-order.c` checks the visual order of 1,000 generated lines in three base directions. A private Wayland test compared copied content with the original UTF-8. A visual check confirmed that Alex 123, 14:30 and (USD 42.50) remain readable inside Arabic text. The initial frame had reversed all three.
- Wrapped text is processed in chunks of up to 4,096 bytes at UTF-8 boundaries. Each wrapped line inherits its paragraph direction and resolves its own runs. Explicit direction controls spanning multiple lines may render differently. Full visual caret placement and partial selection across script boundaries remain unverified.

- The Linux ARM64 run after `a7326b8` passed the 15 parallel test groups from `tests/regression` with 195 private Sway captures. This included 331 native app tests, 28 native provider tests, 24 simulated provider integrations, 45 Gmail tests and 55 Google Calendar tests. The CLI inventory matched 207 methods. The 97 upstream examples cover 49 distinct methods and include 61 expected errors.
- A follow-up test reproduced missing folder permissions after the first JMAP sync. The corrected build passed 333 native app tests, six touch checks and two IME checks. The first-sync, disconnect, unified refresh, push, notification, clipboard, file drop and delayed-save flows were rerun on that build. The tests used temporary homes and fake accounts. Live sign-in, real delivery, accessibility hardware and full rendering equivalence remain unverified.

- At `a7326b8`, the main integration run produced 190 captures. Follow-up checks covered mailbox shortcut hints and attachment removal and discard. A subsequent combined run exposed a delayed-save regression on Ctrl release and a mismatched filename between JMAP event delivery and inbox polling. Both now have focused desktop regressions. See the [verification record](WORKFLOWS.md#verification-record).

- Linux ARM64 checkpoint `ee0d306` passed 298 app tests and the sharded desktop and provider suites. The public image test needed a rerun after the loader started returning intrinsic sizes for scaled images. The subsequent keyboard run checked returning from Settings, moving the caret by mouse, and inserting before an existing subject. A separate test inserts text with Home and replaces the last word with Shift+Left. The search run fetched uncached mail with Enter, continued with Ctrl+Enter, and tested offline selection and retries.

- The [CLI audit](cli/PARITY.md) tracks the backend separately from user workflows. The isolated server matched all 207 method names and passed the 97 reference examples. Tests also checked cancellation of a running provider, idle account and outbox updates, and separation of local address-book imports from cached correspondents.

- The final invitation and selection pass on Linux ARM64 ran 297 native app tests, four touch tests and two IME tests. The staged IMAP build passed 45 native tests, with five additional synthetic RSVP tests. The multiprovider suite passed 24 tests and the JMAP identity fixture passed seven. Forwarded review now shows the sending address and organizer before the ordinary response choices. The desktop fixture verifies that continuing alone does not send a response, and that explicit confirmation queues only one reply. A mock worker now publishes its receipt atomically and the harness waits for it to be consumed. The package smoke test passed on the rebuilt binary.

- Linux ARM64 checkpoint `10e4195` passed all sections of `tests/regression` in separate runs, with 169 captures in private Sway. The final app rebuild passed 295 native tests, four touch tests and two IME tests. The calendar and keyboard checks ran again after the duration and shortcut edits. The New York daylight-saving fixture passed separately. The Gmail test initially counted a prior expected mock send. After the assertion was scoped to the rejected request, all 42 Gmail tests passed. The desktop fallback test waits for the sender lookup before choosing a response. Provider checks included 45 native IMAP tests, 55 Google Calendar tests, 13 CalDAV tests and 24 multiprovider tests. No live messages were sent.

- Linux ARM64 checkpoint `12f3d5d` passed 291 native app tests, four private desktop workflows (pointer, calendar, keyboard and phone), three touch tests and two IME tests. The split run produced 168 captures. A missed initial keystroke required a longer virtual keyboard setup delay. The revised focus script and a timing-sensitive RSVP check passed on repeat. Fixtures included 43 IMAP, 35 CLI, 40 Gmail, 53 Google Calendar, 12 CalDAV and 24 multiprovider tests.

- Linux ARM64 checkpoint `b6ddd7c` completed a single isolated run with 276 native app tests and 162 desktop captures, including 2× scaling, Japanese IME composition in search and compose, and image approval and PNG export. The provider fixtures included 40 Gmail, 47 Google Calendar, 12 CalDAV and 24 multiprovider transport tests. The shell widget used offscreen Quickshell and fake commands.

- Linux ARM64 checkpoint `4d710a8` passed 271 app tests and completed 156 isolated captures. The run resumed at the calendar zoom and tenth-account cases after the compositor missed simulated modifier chords. Both cases passed with a longer pause before input. The run included the CalDAV companion, gallery navigation and staged touch tests. It did not exercise physical touch hardware.

Checkpoint `0566a39` passed 252 app tests, 29 IMAP integration tests, 35 CLI tests, 38 Gmail tests, 44 Google Calendar tests and 24 other provider tests on ARM64. The Sway suite produced 153 captures. A repeated theme change initially failed in virtual keyboard input. After allowing the keyboard to initialize, four focused runs passed and the suite resumed from the affected case. This was a resumed run.


Checkpoint `7487efe` passed 243 app tests, 28 IMAP integration tests, 35 CLI tests, 37 Gmail tests, 42 Google Calendar tests and 22 other provider tests. The headless Wayland run produced 149 captures. A missing Gmail part ID in a test message and a timing assumption in local contact discovery were corrected and rerun. The calendar composer passed in a new isolated compositor after a Sway startup failure. These checks used simulated providers.

Checkpoint `22fa17d` passed 228 app tests. The desktop run produced 136 captures, including continuation of a Gmail thread draft and approved remote pictures. The interrupted desktop run resumed after temporary storage was moved to disk and the SMTP fixture supplied a positive acknowledgment.

Current focused checks include a local ARM64 release archive, an offscreen Quickshell widget with Omarchy controls, a disposable update key and seven activation tests. The signed updater can install on quit or restart. The test did not publish an archive or change the installed application.

Checkpoint `8c5c1e7` passed 214 native app tests, 28 IMAP integration tests, 35 CLI tests, 34 Gmail tests, 33 Google Calendar tests and 21 provider tests. The isolated Sway suite produced 132 captures. Test peers used synthetic credentials. Earlier failures in OAuth fixtures were corrected and the affected suites rerun.


The isolated Linux regression at `e2a5128` produced 123 desktop captures. The final native build passed 205 app tests. The first two runs exposed stale IMAP and Gmail draft expectations. After those fixtures were updated for editable attachments and per-save revisions, all five IMAP draft scenarios and 31 Gmail transport tests passed. Separate suites passed 21 simulated provider tests, 12 Microsoft browser tests, 28 calendar scenarios and 35 CLI checks. No production accounts were used.

Checkpoint `48e0423` passed 190 native app tests, 28 IMAP model and 27 IMAP integration tests, 35 CLI tests, 29 Gmail transport tests, eight calendar model and 26 simulated calendar tests, plus 14 native and 21 simulated provider checks. The isolated desktop run produced 113 captures. The RSVP fixture passed after adding time for keyboard initialization. The signature editor was rechecked after fixing an Alt shortcut that inserted a letter into the recipient field. These checks used simulated accounts.

Headless Sway with synthetic accounts verified selection by Shift-click, the right-click menu, saved sender alias and Reply-To, leaving the draft assistant without changing two paragraphs, and sign-out followed by restart with cached mail and blocked archive. A fake browser recorded the reviewed unsubscribe URL. The email option saved an unsent draft. Isolated provider tests used fake network transports. No live delivery or real credential revocation is covered by these checks.

The follow-up checks used a temporary Sway session and the native EGL renderer. With 80 conversations, wheel input moved the list independently and End selected the final row. Keyboard input into a new Gmail label created the expected two-word name. The Graph fixture selected a custom folder by its stable ID. HEY refreshed Feed without losing the label index. IMAP move confirmation adopted the returned destination ID. Cancelling preserved the original. Account tests verified that a receive-only IMAP profile had no SMTP variables.

The provider draft and inbox integration run passed 95 native app tests, 17 IMAP tests, 19 provider protocol tests and 6 JMAP identity checks. The regression harness captured 74 synthetic desktop scenarios. These include draft saves for all six provider routes and keyboard scrolling in the narrow reader. The IMAP and Outlook draft scenarios use controlled peers and mock receipts.

The next run passed 108 native tests and 18 IMAP tests. The first cross-wrap desktop test failed when two virtual keyboards were used for copying and replacing the selection. After correcting that sequence, the test passed three isolated runs. Resuming there completed all 75 desktop scenarios. The gallery tests used synthetic MIME and provider fixtures. Actual placement inside rich text remains open.

The unified inbox run passed 126 native tests, 23 Gmail tests, 20 provider tests and 28 CLI tests. The desktop run exposed an archive action lost during an automatic read update. After deferring that action, 127 native tests passed. The failed scenario and remaining checks ran separately, bringing coverage to 83 desktop captures. A delayed read, partial archive and undo after restart passed with a synthetic provider.

The next snapshot passed 132 native app tests, 22 IMAP tests, 31 CLI tests and 85 synthetic desktop scenarios. The Google Calendar wrapper initially stopped because its native suite was empty. The three simulated Google transport tests passed separately and the desktop run resumed. The companion then gained native coverage for timestamps, guest updates, RSVP and time zone changes.

The next full run passed 140 native app tests, 22 IMAP tests, 31 CLI tests, 24 Gmail tests, 20 provider transport tests, four native calendar tests and five simulated Google Calendar tests. All 90 desktop captures completed in one run. Coverage includes two-page Gmail search, zoom persistence, cross-paragraph copying and replacement, heavy message fallback and the Original reader.

The following isolated run passed 151 app tests, 24 IMAP integration tests, 31 CLI tests, five native calendar tests and 12 simulated Google Calendar tests. The 95 desktop captures include header details and paginated search. Capture alone does not establish visual correctness. Arabic glyph fallback and month dialog sizing still needed fixes during manual review.

The integration for `6e959e3` passed 169 native app tests, 25 IMAP model tests, 26 IMAP integration tests, 35 CLI tests, 28 Gmail transport tests and 20 provider tests. The desktop run produced 105 captures. The Graph attachment fixture was updated to include item attachments and the affected suites were rerun.

The integration for `61bb22f` passed 176 native app tests, 27 IMAP model tests, 26 IMAP integration tests, 35 CLI tests, 28 Gmail transport tests, eight calendar model tests and 23 simulated Google Calendar tests. There were 111 desktop captures. Installation was rerun with the repository license included in the temporary checkout. One unconfirmed RSVP check failed on timing and passed on rerun. A follow-up version waits for the simulated attachment and reply jobs to finish. Both confirmed and uncertain responses passed with that change. No invitation or email was sent to a live service.

## UI review

| Before | After | Why |
| --- | --- | --- |
| Highlighting appeared only after releasing the mouse | Reader and composer preview the selected range as the pointer moves | The selection can be checked before copying |
| A forwarded reply could enter review without displaying its warning | A distinct review explains address sharing and identifies both parties before the response choices appear | The organizer can see an address outside the original guest list |
| Long keyboard combinations broke across rows | A wider key column keeps shortcuts together at 320, 375 and 420 points | The action stays aligned with its keys |
| Draft review excluded attachments | The review explains restoration and offers a retry if a file is unavailable | A copy cannot silently lose files |
| The empty agenda offered only Month and BloodCal | The agenda exposes Day, Week, Month, Settings, Reminders and New event | Creating an event is possible without learning a shortcut. |
| A phone showed desktop shortcut hints | Portrait and landscape use mailbox navigation and a bottom toolbar on small displays | Search, refresh, compose and selection actions remain reachable. |
| A pending attachment could leave a loading label on another picture | The loading state follows the selected item | A cached photo appears immediately when paging. |
| Complex drafts could only be read | A scrollable review shows recipients, text and expanded web links before making a local copy | A user can keep editing without overwriting the provider version. |
| Compact account buttons placed their labels at the upper left | The provider names are centered within 44-point targets | Both rows are easier to scan, with a geometry check for all six labels. |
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
| The assistant clipped long agent names in a 375-pixel window | Compact controls fit four names | Users can identify the selected agent |
| The draft body had little room on small displays | Reduced padding and a taller dialog leave more room for text | More of the draft stays visible during editing |
| Collapsed Gmail labels were inaccessible in the compact view | Reused the sidebar’s disclosure controls in the dialog | Labels can be reopened after resizing |
| A sender’s dark heading lost its light background | Draw the sender background on a container and check contrast | Original mode keeps the heading readable at both tested widths |
| A soft wrap ended a keyboard selection | Shift and arrow keys follow the original paragraph | Copy and replacement work across visual lines |
| Archive could disappear during an automatic read update | Deferred the action until the update finished | Fast keyboard triage preserves the selected messages |
| Recipient and subject hints disappeared while typing | Persistent labels and a theme-colored outline follow focus | Recipients, subject and body stay identifiable when returning from Settings or editing a populated draft |
| Label actions filled a phone screen | A compact options dialog shows the account, label and available shortcuts | The mailbox stays visible behind the dialog |
| Deletion shared the options screen | A separate review names the label and explains the effect on its children | Escape returns without changing the mailbox |
| A message could hide all picture metadata behind a second action | Cached picture details appear as centered file types | A reader can choose which image to load |
| Quoted history and signatures appeared as summaries | Both sections can be edited in the composer | A one-off correction leaves the saved account signature intact |
| The image viewer enlarged small pictures while showing 100% | Fit keeps small images at their original dimensions and centers them | Zoom starts at the actual displayed scale |
| Pending questions looked like plain text | Edit and Remove sit beside each queued question | Questions can be revised before the agent receives them |
| A narrow reply review offered two Back buttons | One Back button stays in the header | More room for the quote and delivery controls |
| Mailbox names could be mistaken for public identities | Separate labels explain who sees each name. Reply review uses the sender address when available | Check the identity before sending |
| Mailbox shortcuts required memorizing positions | Hold Ctrl to reveal the current mailbox numbers. Switching workspaces clears the hints | The numbers follow the visible folders |
| An incomplete swipe snapped to rest | A damped return stops if the row changes | The user can see the action was cancelled |
| A read-only JMAP mailbox silently lost toolbar actions | The toolbar explains the restriction and leaves local snooze available | A user can distinguish a permission limit from an empty selection |
| English names and times appeared backwards in Arabic replies | The reader shapes each directional run separately. Selection and copy retain the original text | Names and times stay readable in context |

The screen harness exercises 375-pixel, 480-pixel, desktop and 2× layouts. Physical devices, screen readers, production mailboxes and complete keyboard equivalence remain unverified.
