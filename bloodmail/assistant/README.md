# Mail assistant

Build the Linux CLI with `./build-linux`. Run `./test-assistant` to build and test it with fake agents.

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

The CLI accepts `codex` and `claude`. Install and sign in to the chosen CLI separately. The command refuses requests without consent. History is optional and is sent with the request. The command does not save history.

The response contains `answer` and an optional `draft` with `subject` and `body`. Display a draft for review. The assistant cannot send or edit mail.

The CLI starts agents in `/` with fixed arguments that disable tools, plugins, and web search where supported. Agent versions must support these flags. OpenCode is unavailable because this implementation cannot enforce its tool restrictions through a one-shot CLI. Tests use fake executables and do not contact providers.
