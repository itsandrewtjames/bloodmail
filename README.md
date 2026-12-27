<p align="center"><img src="bloodmail/desktop/bloodmail.svg" width="104" alt=""></p>

# BloodMail

BloodMail is a keyboard-driven email client for Linux and Wayland, written in [Blood](https://github.com/anomalyco/blood). Read conversations, search across accounts, manage folders and labels, and handle invitations alongside [BloodCal](https://github.com/itsandrewtjames/bloodcal).

BloodMail is an independent fork of **[Omamail](https://github.com/huacnlee/omamail)** by **Jason Lee (huacnlee)** and contributors. It runs without Omamail installed.

![BloodMail showing a conversation in the demo inbox](docs/inbox.png)

## Try the demo

Install Blood 0.0.19 and the [Linux build dependencies](bloodmail/README.md#try-the-demo), then run

```sh
git clone https://github.com/itsandrewtjames/bloodmail.git
cd bloodmail/bloodmail
blood pkg fetch
./build-all
./run-linux --demo
```

The demo uses sample messages in a separate mailbox. Press **J** or **K** to move, **Enter** to read, **C** to compose, **/** to search and **F1** for [keyboard shortcuts](bloodmail/KEYS.md).

## Install and connect

From the same directory, run `./install-linux` to install under `~/.local`. For Omarchy’s Papercraft icon and optional inbox widget, use `./install-linux --omarchy-theme --omarchy-widget`. Launch **BloodMail** from your application menu or run `bloodmail`. Installation leaves your default mail app unchanged.

Choose Gmail, Microsoft 365, Outlook, HEY, JMAP or IMAP/SMTP. The [setup guide](bloodmail/README.md#open-real-mail) covers provider credentials, local mail and optional calendar connections. This is a development build. Review the [tested workflows and limitations](bloodmail/PARITY.md) before connecting a live mailbox.

## Source and credits

The [app](bloodmail) and [CLI](bloodmail/cli/README.md) are written in Blood. The Wayland graphics host uses C and EGL. Shell and Python helpers handle desktop and provider integrations. The optional Omarchy widget uses QML.

Thank you to **Jason Lee and the [Omamail contributors](https://github.com/huacnlee/omamail/graphs/contributors)** for the original application, keyboard workflows and [API contract](bloodmail/tests/fixtures/backend-api.json). The [MIT license](LICENSE) retains the original copyright notice. BloodMail also uses [BloodCal](bloodmail/LICENSE-BloodCal) and [Blood graphics code](bloodmail/graphics/LICENSE).
