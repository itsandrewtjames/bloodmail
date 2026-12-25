# BloodMail for Linux

BloodMail is a native Wayland mail reader and composer built with Blood 0.0.19. It shares BloodCal’s Omarchy palette and EGL renderer. It runs independently of the upstream Omamail app at the repository root. This is a development build. See [supported workflows and gaps](PARITY.md) before connecting an account.

## Try the demo

From this directory, use a Blood toolchain and a Linux environment with Wayland, EGL/GLES, Fontconfig, HarfBuzz, FreeType, OpenSSL and their development headers. The launcher and helpers use Bash, curl, jq, Python 3, iconv and util-linux. Noto Sans CJK helps display East Asian mail. The build scripts also check the toolchain location used by BloodCal.

```sh
blood pkg fetch
./build-all
./run-linux --demo
```

The demo uses synthetic mail in a separate cache. Press J or K to select, Enter to read, C to compose, / to search, or F1 for help. Press I for attachments and invitations. Alt+C opens the optional BloodCal agenda. Alt+M opens its month view. Click a day to create a local event or edit a non-recurring local timed event. Google RSVP requests require confirmation and BloodCal support for that invitation. Esc closes a dialog. An edited draft prompts you to save or discard.

To install under your home directory, run `PREFIX="$HOME/.local" ./install-linux`. The optional flag `--with-mailto` advertises mailto support. The optional flag `--omarchy-theme` adds a Papercraft icon template. Installation leaves mail defaults and hotkeys alone.

## Open real mail

For a local file, close the normal mailbox window, run `./run-linux import /absolute/path/message.eml` or import a Maildir, then run `./run-linux`. Keep originals available for attachments. The app stores readable mail and drafts in the private directory `$XDG_DATA_HOME/bloodmail`, defaulting to `~/.local/share/bloodmail`. This cache is unencrypted and limited to 64 MiB. Do not share it.

For provider setup, follow [Gmail](gmail/README.md), [IMAP and SMTP](imap/README.md), or [Graph, JMAP and HEY](providers/README.md). For example, after creating a Gmail desktop client, run these commands from this directory.

```sh
./run-linux gmail setup /absolute/path/client.json
./run-linux gmail login
./run-linux sync gmail:you@example.com
./run-linux
```

Use your actual address. For other providers use `./run-linux sync imap`, `sync graph`, `sync jmap` or `sync hey`. Refresh inside the app with F5. Accounts can enable automatic checks during the session. Set `BLOODMAIL_AUTO_SYNC=1` to start with checks enabled. Set `BLOODMAIL_NOTIFICATIONS=0` to disable new mail counts.

Mailbox keys update the **local cache**. Z undoes the last local change. For an immediate change to one message on a supported server, press M and choose the action. Server changes cannot be undone locally. Refresh merges snapshots and retains cached flags and messages. It does not mirror deletes or every remote change.

Ctrl+S saves locally. Ctrl+O opens the attachment picker. Drafts store paths, so the file content at send time is what gets shared. Review the listed paths and keep the files in place until delivery. Gmail and SMTP accept up to ten files with a 16 MiB aggregate limit and additional provider limits. JMAP and Graph accept ten files totaling 2 MiB. HEY attachments are unavailable. Shift+Enter appends a body line and Alt+Up or Alt+Down changes lines. Ctrl+Enter opens review. Check the sender, recipients and content, then confirm to schedule delivery. Alt+Z cancels within ten seconds. Keep BloodMail open during submission. After an ambiguous failure, check the provider before retrying. The app never automatically retries delivery.

The [optional assistant](assistant/README.md) shares selected message content and conversation with an external CLI only when you submit a question. Review any suggested reply yourself.

## Validate

Run `./tests/regression /tmp/bloodmail-screens`. Tests require a working headless Sway EGL backend, grim, wtype, OpenSSL and Python. The suite uses synthetic messages, mock programs and loopback peers. It runs native tests in the staged renderer build. Running the root package tests directly skips the required native compiler flags.

The [screen harness](tests/screen) accepts `DATA=demo`, `empty`, `extreme`, `invite` and `mock`. For example, run `DATA=extreme MODE=375x650 ./tests/screen /tmp/reader.png Return` to check a narrow reader.

## Credits

Based on the workflows of [Omamail](https://github.com/huacnlee/omamail) by huacnlee and contributors. The upstream MIT license is in [the repository root](../LICENSE). The [suite sync script](sync-suite) pins BloodCal theme and renderer sources. See [BloodCal license](LICENSE-BloodCal) and [renderer license](graphics/LICENSE).
