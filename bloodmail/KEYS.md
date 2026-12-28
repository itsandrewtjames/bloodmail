# Keyboard shortcuts

The upstream reference is [the original keymap](https://github.com/huacnlee/omamail/blob/bb6168bae6a335cb9389d51bd98c960c2b1cce81/src/keys/keymap.ts) and its explanation is in [the keyboard guide](https://github.com/huacnlee/omamail/blob/bb6168bae6a335cb9389d51bd98c960c2b1cce81/docs/KEYS.md). Native bindings live in `view.blood`, `keyboard.blood`, `account_picker.blood`, and the individual editors. Press `?` or `F1` in mail for the in-app guide.

## Mail

| Key | Action |
| --- | --- |
| `V` | Search Move destinations by typing a label or folder name |
| `Up`, `Down`, `Page Up`, `Page Down` in Move | Highlight a matching destination |
| `Enter`, `Alt+1` through `Alt+9` in Move | Review the highlighted or numbered match. `Ctrl+Enter` confirms the server change |
| `Ctrl+N` or `Enter` with no matching Gmail label | Start a label using the search text. After creation, review the move |
| `Ctrl+O` / `Ctrl+L` in Gmail Move | Open options for the highlighted label or switch to adding and removing labels |
| `Ctrl+R` in Move | Refresh the current account’s destinations |
| `Ctrl+Shift+L` | Manage the current custom Gmail label or supported IMAP or Outlook folder |
| `R`, `S`, `M`, `T`, `D` in options | Rename, add a Gmail sublabel, review a move, toggle monitoring or review deletion where supported |
| `J` / `K`, `Down` / `Up` | Move between conversations |
| `Alt+Up` / `Alt+Down` | Open the first or last loaded message |
| `Home` / `End` | Select the first or last loaded row |
| `Enter`, `O`, `Right`, `Ctrl+O`, `Ctrl+Down` | Open the selected message |
| `U`, `Left`, `Ctrl+Up` in the reader | Return to the list |
| `Alt+D` in a Gmail conversation | Continue editing the first saved thread draft |
| `Alt+R` on a single invitation in Attachments | Review an email reply. For a forwarded invitation, check the mailbox and organizer, then press Ctrl+Enter to continue. |
| `Alt+1`, `Alt+2`, `Alt+3` in invitation review | Choose Yes, Maybe or No. Ctrl+Enter confirms the response. |
| `Alt+H`, `Alt+R` in the reader | Toggle address details, cycle Reader / Original / Plain text |
| `N` / `P` in the reader | Older or newer conversation member |
| `Shift+J` / `Shift+K` | Scroll the reader |
| `Space` / `X`, `Ctrl+A`, `Shift+Up` / `Shift+Down` | Toggle a row, select all loaded rows, extend the selection |
| `E`, `D`, `S` | Archive or restore, trash or restore, star or unstar |
| `Ctrl+Backspace`, `Shift+I`, `Shift+U` | Trash or restore, mark read, mark unread |
| `V`, `B`, `M`, `I`, `L` | Move, open web message, server actions, attachments, review links |
| `Alt+I`, `Left` / `Right`, `Ctrl+Enter` | Review pictures, step between pictures, approve only the selected destination |
| `+` / `-`, `0` | Zoom or fit the current picture |
| `Ctrl+S`, `Ctrl+O` in Message pictures | Save or open a PNG of the loaded picture |
| `Alt+U`, `Shift+B` | Review unsubscribe options, open the current Gmail search in the browser |
| `R`, `A`, `F`, `C`, `Alt+G` | Reply, reply all, forward, compose, ask assistant |
| `/`, `Enter`, `Ctrl+Enter` | Filter cached mail, submit a connected search, load more results or retry |
| `Ctrl+1` through `Ctrl+9` | Open the corresponding mailbox slot. Hold Ctrl to see the numbers in the sidebar |
| `Alt+1` through `Alt+0`, `Ctrl+Alt+0` | Switch to a numbered account or all accounts |
| `Alt+A` | Search and switch accounts |
| `Ctrl+=`, `Ctrl+-`, `Ctrl+0` | Adjust or reset reader text size |
| `Ctrl+A` in the reader | Open selectable message text |
| `Z`, `Alt+Z` | Undo the last change, cancel a pending send |
| `Alt+C`, `Ctrl+Shift+C`, `Alt+M` | Open calendar agenda or month view |
| `[`, `?`, `F1` | Toggle sidebar, show shortcuts |
| `Ctrl+R`, `F5`, `Ctrl+,` | Refresh mail, open preferences |
| `Ctrl+Shift+,`, `Alt+P` in Accounts | Open account management, then Contacts |

The native account picker filters by account name or address. Use `Up` and `Down`, or `Ctrl+K` / `Ctrl+P` and `Ctrl+J` / `Ctrl+N`, to move through matches. `Enter` selects and `Escape` closes. `Alt+0` opens the tenth account. Use the picker for additional accounts.

Drag across formatted text or paragraphs in the reader and press `Ctrl+C` to copy. The reader’s Select text action opens a plain-text selection view. Use the mouse or arrow keys to select, `Ctrl+A` to select the displayed text, and `Ctrl+C` to copy. Copy all includes text beyond the selection view’s 65,536-byte or 2,048-line limit. Rich messages retain their formatting and links in the normal reader.

## Compose and editors

| Key | Action |
| --- | --- |
| `Ctrl+Enter` | Review the outgoing message |
| `Ctrl+S` | Save the draft locally |
| `Ctrl+Shift+S` | Save to the provider when supported |
| `Ctrl+O`, `Ctrl+B` | Attach a file, toggle bold on the paragraph |
| `Enter`, `Ctrl+J`, `Alt+Up` / `Alt+Down` | Split or join paragraphs, move between paragraphs |
| `Alt+P`, `Alt+S`, `Alt+F` | Pick a contact, edit sender, open formatting |
| `Alt+G`, `Alt+Q`, `Alt+D` | Ask about the draft, include or exclude the original, detach composer |
| `Up` / `Down`, `Enter` in a suggestion list | Navigate or accept a suggestion |
| `Up` / `Down`, `Enter`, `Alt+1/2/3` in Contacts | Select contacts, add to the current field, choose To/Cc/Bcc |
| `Alt+D` in a message chat | Review the latest reply when the last response contains a draft |
| `Alt+Q`, `Alt+E` in a proposed reply | Toggle quoted history or open the full draft editor |
| `Escape` | Close the current layer and offer draft choices when needed |

Some shortcuts depend on the provider, the current field, or the presence of a quote. Text entry owns ordinary characters and editing shortcuts. Recipient suggestions are scoped to the selected sending account.

In Contacts Books, `Alt+L` discovers or refreshes local address books and `Alt+Shift+L` stops using them. `Ctrl+Enter` confirms local discovery. Google and CardDAV discovery use the visible consent controls.

In Accounts, choose a mailbox and press `N` to open its mailbox and sender names. `Ctrl+Enter` saves and `Esc` cancels.

In the assistant question field, `Enter` sends, queues a follow-up during an active request or chooses a command. `Shift+Enter` inserts a newline. Arrow keys move between lines when the command picker is closed.

## Calendar

| Key | Action |
| --- | --- |
| `J` / `K`, `Down` / `Up` | Select an event |
| `Enter` / `O` | Open the selected event |
| `D` / `W` / `M` / `A` | Day, week, month, agenda |
| `H` / `L`, `Left` / `Right` | Previous or next period in the grid or agenda |
| `G`, arrow keys, `Enter` | Open the date picker, move by days or weeks, go to the selected date |
| `Page Up` / `Page Down` in the picker | Move by month. Hold Shift to move by year |
| `T`, `C`, `U` | Today, create event, undo an eligible local change |
| `Enter`, `Ctrl+Enter` in the description | Insert a newline, save the event |
| `Ctrl+=`, `Ctrl+-`, `Ctrl+0` | Adjust hour height in five-point steps or reset to automatic sizing |
| `Alt+C`, `Ctrl+Shift+M` | Return to mail |

The agenda shows today through the next six days. Its day, week, month, create, and undo shortcuts are available. Use H and L to move by seven days, or G to jump to a date. Undo can return to the month grid after a change. Event and guest editor shortcuts depend on the focused field and available suggestions.

## Native differences and remaining gaps

| Area | Status |
| --- | --- |
| Account navigation | Searchable picker and numbered jumps are available. `Ctrl+Alt+0` selects all accounts. |
| Settings | `Ctrl+,` opens preferences. Use `Ctrl+1` through `Ctrl+4` for Reading, Mail, Assistant and About. `Ctrl+Shift+,` opens account management. |
| Shortcut sheet | The native guide is maintained separately from the key handlers. Upstream generates its sheet and status hints from one binding table. |
| Calendar agenda | Move through seven-day periods with H and L. T returns to today. |
| Overlay navigation | Native dialogs close one layer at a time. Help supports arrows, J/K, Page Up/Down, Space, Shift+Space and Home/End. Compose returns to the previously focused field after Preferences. Broader upstream navigation history remains open. |
| Reader selection | Both support selecting formatted text directly. BloodMail also offers a plain-text view for keyboard selection and copying a long message. |
| Platform input | Linux Alt chords and IME composition use the Blood UI input patch. Automated input tests cover routing and composition suppression. Physical IME behavior depends on the desktop input method. |

Native keyboard routing has focused tests in `keyboard.blood`, `account_picker.blood` and `contacts.blood`. The synthetic screen tests exercise contact selection, local discovery and removal alongside the regression runner.
