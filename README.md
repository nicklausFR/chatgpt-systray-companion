# ChatGPT Systray Companion

Quick access to ChatGPT from the Windows system tray. Companion was created after the classic ChatGPT app was retired, as a lightweight option for everyday chats alongside the full Codex desktop workspace.

Built with Python and PySide6, it connects to the standalone Codex app-server via JSON-RPC over stdio.

[Windows releases](https://github.com/nicklausFR/chatgpt-systray-companion/releases) · [Codex CLI setup](https://learn.chatgpt.com/docs/cli)

## What’s new

- Add details while ChatGPT is replying, or answer follow-up questions directly in the chat.
- Paste a direct image link to attach the image when you send your message. WebP is supported.
- Choose Fast mode on supported models and schedule Codex CLI update checks.

## Screenshots

<table>
  <tr><th>Dark · Adding a clarification</th><th>Light · Answering a question</th></tr>
  <tr>
    <td><img src="docs/images/screenshot-dark.png" alt="A clarification limits the kickoff to 30 minutes and requests a Markdown agenda" width="380"></td>
    <td><img src="docs/images/screenshot-light.png" alt="A follow-up question with 30 minutes selected as the meeting length" width="380"></td>
  </tr>
</table>

## Runtime

- Markdown chat with image previews and image, PDF, DOCX, and text attachments.
- Searchable local JSON history with dated chat branches, one row per exchange, and archived files. Restoring a chat seeds a new Codex thread with the saved context.
- Per-chat workspace with `inputs/` for originals and `exports/` for generated files. Codex turns use `workspace-write`.
- Account, model, and reasoning controls below the composer. The account menu reads remaining quotas and reset times via `account/rateLimits/read`.
- **Continue in Codex** opens a desktop chat draft with a reference to the local transcript and files.

## Run from source

Requires Python 3.11 and a standalone Codex CLI. Companion reuses the CLI authentication.

```powershell
python -m pip install -r requirements.txt
python app.py --show
```

## Build

```powershell
python -m pip install -r requirements-build.txt
python build_exe.py
```

Output `dist/chatgpt-systray-companion.exe`. Builds with `--dist-dir` also write a copy to the requested directory.

For Windows sign-in from this checkout, put a shortcut to `pythonw.exe -B "<checkout>\windows_startup.py"` in `shell:startup`. Each successful build updates the startup executable. If Companion is running, the launcher activates the completed build at the next sign-in, when Windows releases the executable.

## Checks

```powershell
python -m unittest discover -s tests -v
python app.py --smoke-test --report diagnostic.json
python translations/build_catalogs.py --check
```

## License

[GPL-3.0](LICENSE)
