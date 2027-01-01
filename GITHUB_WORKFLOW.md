# GitHub Follow-Up Workflow

Issue #1: [Package the GitHub follow-up workflow into a repeatable daily-driver loop](https://github.com/Midtown-Technology-Group/mail-triage/issues/1)

## The Workflow

A daily operator pattern for clearing GitHub notification mail efficiently:

1. **Inspect** GitHub notification mail in inbox
2. **Decide** — mark read, archive, or create follow-up task
3. **Act** — execute the decision via `mail-triage` and `todo`

## Heuristic: Oldest-First GitHub Notification Cleanup

Review the oldest candidates within the newest unread messages returned by the limit.
Sender and subject matches are hints. Check the message before acting.

```powershell
# Step 1: Preview candidates in the latest 50 unread messages
$inbox = .\invoke.ps1 --output json inbox --unread-only --limit 50 | ConvertFrom-Json
$inbox |
    Where-Object {
        $_.sender -match 'GitHub' -or $_.sender_address -like '*@github.com' -or
        $_.subject -match '\[GitHub\]'
    } |
    Sort-Object received_at

# Step 2: For each GitHub notification, decide:
#   - Mark read: Bot chatter, already-handled CI, noise
#   - Archive: Reviewed but no action needed
#   - To Do: Requires actual follow-up
```

## Decision Framework

| Type | Pattern | Action |
|------|---------|--------|
| **Bot chatter** | Dependabot, automated checks, notifications with no human action needed | `.\invoke.ps1 read <id>` |
| **Reviewed/No action** | PRs you're not involved in, FYI notifications | `.\invoke.ps1 move <id> --to archive` |
| **Needs follow-up** | Reviews requested, failed CI on your PRs, issues to respond to | Create To Do task |

## Daily Recipe (Scriptable)

```powershell
# morning-cleanup.ps1 — GitHub notification triage

$env:MAIL_TRIAGE_SCOPES = 'Mail.ReadWrite'

# 1. Review likely GitHub senders in the latest 25 unread messages
$inbox = .\invoke.ps1 --output json inbox --unread-only --limit 25 | ConvertFrom-Json
$githubMail = $inbox |
    Where-Object { $_.sender -match 'GitHub' -or $_.sender_address -like '*@github.com' } |
    Sort-Object received_at

# 2. Interactive triage
foreach ($msg in $githubMail) {
    Write-Host "`n[$($msg.id)] $($msg.subject)" -ForegroundColor Cyan
    Write-Host "   From: $($msg.sender) <$($msg.sender_address)> | $($msg.received_at)" -ForegroundColor Gray

    $action = Read-Host "[R]ead, [A]rchive, [T]odo, [S]kip?"

    switch ($action.ToLower()) {
        'r' { .\invoke.ps1 read $msg.id; Write-Host "Marked read" -ForegroundColor Green }
        'a' { .\invoke.ps1 move $msg.id --to Archive; Write-Host "Archived" -ForegroundColor Yellow }
        't' {
            # Create follow-up task
            $subject = $msg.subject -replace '^(\[GitHub\]|Re: )+', ''
            .\..\todo\invoke.ps1 add item "GitHub: $subject" --list "Work" --star
            .\invoke.ps1 read $msg.id
            Write-Host "Created To Do + marked read" -ForegroundColor Magenta
        }
        's' { Write-Host "Skipped" -ForegroundColor Gray }
    }
}

Write-Host "`nTriage complete. Check your To Do list for follow-ups." -ForegroundColor Cyan
```

## Acceptance Criteria

- [ ] Define the exact safe heuristic for oldest-first cleanup (documented above)
- [ ] Document when to mark read vs archive vs create To Do (decision table above)
- [ ] Run the loop on real inbox batches at least 3 times
- [ ] Capture friction points and refine commands/docs

## Nice-to-Haves (Future)

- [ ] Compact scriptable command recipe for daily use (see `morning-cleanup.ps1` above)
- [ ] Clearer archive-vs-read guidance for bot chatter vs actionable failures
- [ ] Possible integration: `mail-triage github-triage` subcommand?

## Reporting Results

Add your findings as comments on Issue #1, or open a PR with improvements to:
- This `GITHUB_WORKFLOW.md` document
- README.md with refined usage examples
- New commands or flags if friction shows up
