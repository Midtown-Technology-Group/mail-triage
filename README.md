# Mail Triage CLI

Inbox triage and delegated mail actions for the Midtown toy chest.

Project site: <https://midtown-technology-group.github.io/mail-triage/>

## Required Scope

- `Mail.ReadBasic`

This toy uses the shared `MTG Shared Microsoft Auth` app registration unchanged.

## Write Bundles

- own mailbox triage + mutate: `Mail.ReadWrite`
- own mailbox triage + send: `Mail.ReadWrite`, `Mail.Send`
- own + shared mail triage + send: `Mail.ReadWrite`, `Mail.Send`, `Mail.ReadWrite.Shared`, `Mail.Send.Shared`

We are intentionally keeping folder-management scopes like `MailboxFolder.ReadWrite` out of the baseline until a concrete toy needs them.

## Environment

```powershell
$env:MAIL_TRIAGE_CLIENT_ID='e02be6f7-063a-46a6-b2cc-109d5f51055c'
$env:MAIL_TRIAGE_TENANT_ID='a3599b15-c39c-4b41-a219-7e24dd5b5190'
$env:MAIL_TRIAGE_SCOPES='Mail.ReadBasic'
$env:MAIL_TRIAGE_AUTH_MODE='wam'
$env:MAIL_TRIAGE_ALLOW_BROKER='true'
```

This toy now shares the Midtown Graph token cache with the other local toys by default, so a successful WAM sign-in in `todo`, `mail-triage`, `file-finder`, or `calendar-glance` should usually be reusable. Set `MTG_AUTH_CACHE_NAMESPACE` only when you want an isolated cache for testing. If your broker has multiple signed-in Microsoft accounts, set `MTG_AUTH_ACCOUNT_HINT` to the preferred UPN so silent reuse lands on the right mailbox before prompting.

## Usage

```powershell
.\invoke.ps1 inbox --unread-only --limit 10
.\invoke.ps1 senders --limit 25
.\invoke.ps1 --output json inbox
.\invoke.ps1 read-matching --unread-only --limit 250
.\invoke.ps1 read AAMk... --mailbox me
.\invoke.ps1 move AAMk... --to archive
.\invoke.ps1 send --to person@example.com --subject "Test" --body "Hello"
.\invoke.ps1 send --to person@example.com --subject "Shared test" --body "Hello" --mailbox shared@example.com
```

## Commands

- `inbox`: List recent messages with sender, received time, and read state.
- `senders`: Summarize the busiest senders in the selected inbox slice.
- `read-matching`: Mark the selected unread inbox slice as read, following Graph pagination for limits above 100.
- `read` / `unread`: Mark specific messages as read or unread.
- `move`: Move specific messages into another folder.
- `delete`: Delete specific messages.
- `send`: Send a message from your mailbox or a shared mailbox you can access.

## Recovering from an incomplete `read-matching`

Each invocation selects mail again and can pick up new arrivals. For a retry, use
`read --mailbox <original-mailbox> -- <exact-id> ...` with the same account and
only the original IDs you have verified still need the change.

An incomplete batch prints a receipt and exits 1. Ctrl+C during a batch or
retry wait prints the receipt and exits 130. With `--output json`, check
`complete` and `cancelled`. Keep the receipt private. The CLI writes no recovery file.

- `ids` and `count` cover confirmed updates. Leave them out of retries.
- `failed_ids` were rejected. Resolve the cause before retrying.
- `uncertain_ids` may already have changed. Check their state before taking any further action.
- `unattempted_ids` were selected but never submitted.

The CLI retries only explicit throttles (429). Whole-batch and per-item
responses share a limit of three submissions per ID. A throttle remains a known
rejection during backoff. An interrupted submission is uncertain.
The CLI waits for the longest applicable `Retry-After`, with exponential
backoff if absent or invalid. It stops on an ambiguous write, exhausted retries
or a requested wait over five minutes. The receipt reports any remaining wait
in `retry_after_seconds`, measured from when the operation stopped.

## Windows MSI

GitHub releases can publish a Windows MSI for `mail-triage`. The MSI installs per-machine under `Program Files` and adds the install folder to the system `PATH`, so installation requires administrator rights. If Windows blocks installation or PATH updates, rerun the installer from an elevated shell or contact IT.

## Project Site

This repo includes a lightweight GitHub Pages site in `docs/`.

## License

GPL-3.0-or-later.
