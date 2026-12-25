# Mail assistant

Build the Linux CLI with `./build-linux`. Run `./test-assistant` to build and test it with fake agents.

## Chat in the mail window

Press Enter during a request to queue a follow-up. Up to 20 follow-ups can wait in one chat. Each runs after the previous reply. Edit moves a waiting question back to an empty input. Remove drops it. Stopping a request or getting an error pauses the queue. Review the pending questions before choosing Resume. Pending questions are session-only.

The Ask panel keeps separate chats for each account and message. Completed exchanges are saved under `BLOODMAIL_DIR/assistant` in private files. The file name is a hash of the account and message identifiers. The message body is supplied again when the owner sends a question.

Saved replies and event suggestions stay with the turn that produced them. Choose a proposed reply to review it. The agent provides a subject and body. BloodMail obtains the addresses from the original message or draft. Check To and Cc, switch quoted history on or off, and use Edit draft for other changes. Direct delivery requires a matching original context. The app retains up to 1,024 local status records to guard against sending a proposal twice. Undo preserves a draft.

Enter `/history` to read saved chats for the selected message. Enter `/clear` to start a fresh chat while keeping earlier chats in History. Changing the agent or model also starts a fresh chat. Enter `/diagnose` to see the selected agent and whether private storage is available. These commands run locally and do not contact an agent.

History files contain the chat text in plaintext. Keep the data directory private and include it in your backup and deletion decisions. The app limits each chat to 100 turns and each message history file to 1 MiB. If a chat is full, use `/clear` to start another.

## Ask about a message

Run `./bloodmail-assistant ask` only after the owner explicitly approves sending the selected message and question to the selected agent. Pass JSON on standard input.

```json
{
  "agent": "codex",
  "sender": "Jane",
  "subject": "Test",
  "body": "Message text",
  "question": "Summarize this message",
  "consent": true,
  "history": [
    {"role": "user", "text": "Earlier question"},
    {"role": "assistant", "text": "Earlier answer"}
  ]
}
```

The CLI accepts `codex`, `claude`, `opencode` and `system`. Install and sign in to the chosen CLI separately. System default resolves through `omarchy-default-agent` and refuses unsupported choices. Set an optional `model` to a validated model ID. The command refuses requests without consent. History is optional and is sent with the request. The standalone command does not save history. The mail window saves completed exchanges separately.

The response contains `answer` and an optional `draft` with `subject` and `body`. Calendar requests can also return up to ten `events`. Each event includes a title, local date and times, location, notes, and an all-day flag. A multi-day event can include an inclusive `endDate`. The adapter also accepts an event array with RFC 3339 timestamps and converts those timestamps to local time. Review each event or draft before saving. The assistant cannot send or edit mail.

The CLI starts agents in `/` with fixed arguments that disable tools, plugins, and web search where supported. Agent versions must support these flags. OpenCode runs through `opencode-run.py` with a private configuration directory, a restricted agent, and no MCP or plugin configuration. It imports only model and provider configuration. Set `BLOODMAIL_ASSISTANT_ROOT` to the absolute assistant directory when invoking the standalone binary with OpenCode. The app worker sets this automatically. Tests use fake executables and do not contact providers.
