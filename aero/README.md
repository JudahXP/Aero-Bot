# Aero

Discord bot for a creator community and the **Outlast** Minecraft competition. Python 3.11+, one server per bot.

## 1. Create the Discord application
1. Go to <https://discord.com/developers/applications>, create **New Application** named `Aero`.
2. **Bot** tab: **Reset Token** and copy it. Under *Privileged Gateway Intents* enable
   **Server Members Intent** and **Message Content Intent**.
3. **OAuth2 > URL Generator**: scopes `bot` and `applications.commands`. Permissions: View Channels,
   Send Messages, Send Polls, Send Messages in Threads, Create Public Threads, Create Private Threads, Manage Threads,
   Embed Links, Read Message History, Manage Messages, Manage Roles, Manage Channels, Kick Members,
   Ban Members, Moderate Members, Connect, Mention Everyone. Open the URL and invite the bot.
4. In **Server Settings > Roles**, drag Aero's role **above** every role it assigns or moderates.

## 2. Get API keys
- **Gemini:** <https://aistudio.google.com/apikey>. Note that on Google's unpaid tier, submitted content
  may be used to improve their products. Ticket summaries send ticket text, so use a billed project for those.
- **YouTube (optional, recommended):** in Google Cloud Console enable *YouTube Data API v3* and create an
  API key. Without it, uploads still post from RSS, but there is no live detection (scheduled streams
  post as uploads) and no subscriber counter.
- **Channel ID:** YouTube Studio > Settings > Channel > Advanced settings.

## 3. Prepare the server
- Create the roles and channels listed in `.env.example`.
- `#outlast-apps`, `#qna-review`, `#mod-logs`: visible to staff and Aero only.
- Stats: two voice channels with **Connect** denied to @everyone and allowed for Aero.
- Turn on **Developer Mode** (User Settings > Advanced), then right-click to **Copy ID**.

## 4. Run locally
```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # Windows: copy .env.example .env
# fill in .env
python tests/smoke_test.py         # offline self-check
python -m unittest discover -s tests
python bot.py
```
Edit `data/server_rules.md` and `data/outlast_context.md`; `/ask` only answers from these and the FAQ.
Add bad domains to `data/scam_domains.txt` (restart to reload).

## 5. First-time setup in Discord
Run `/roles` and `/ticketpanel` where those panels belong. Add FAQ entries with `/faqadd`.
Follow the Outlast setup below before publishing an application panel.

## Finding commands

Open `/help` for the full directory. Select a category for descriptions of community commands,
staff tools, moderation, tickets, daily polls, Outlast applications or competition commands.
Existing slash-command names still work. XP costs already rise by level (100, 155, 220, 295…).
No XP migration is needed.

## Ticket maintenance

- `/tickets list` privately lists open tickets and interviews, 35 per page.
- `/tickets refresh` reconciles missing, interrupted or already locked and archived tickets.
- `/tickets reset confirm:RESET` locks and archives all tracked open tickets and interviews.
  This keeps transcripts and database history. The displayed counter restarts at zero after a
  successful reset. If Discord refuses any thread, numbering stays unchanged. Fix permissions
  and retry. Rebuilding or restarting Aero never triggers the reset.

## Alert roles and channels

Use numeric Discord IDs in the environment. Set each ping role to a dedicated, unprivileged role
that members can safely assign themselves. Make it mentionable or grant Aero permission to mention
roles in the announcement channel. Restart and repost `/roles` to show the new buttons.

| Alert | Discord destination | Role |
| --- | --- | --- |
| Community poll | `/poll setup` | `POLLS_ROLE_ID` for @Polls Ping |
| YouTube video | `UPLOADS_CHANNEL_ID` | `UPLOADS_ROLE_ID` |
| YouTube LIVE | `STREAMS_CHANNEL_ID` | `STREAMS_ROLE_ID` |
| TikTok LIVE | `TIKTOK_CHANNEL_ID` | `TIKTOK_ROLE_ID` or `STREAMS_ROLE_ID` if unset |

For YouTube set `YOUTUBE_CHANNEL_ID`, `YOUTUBE_API_KEY` and `LIVE_CHECK_ENABLED=true`.
When live checking is configured, an API outage delays alerts until Aero can classify the video.
Aero checks every three minutes. First startup skips old uploads and announces an active stream once.

For TikTok LIVE, set `TIKTOK_USERNAME` to your handle, set the channel ID and enable live checks.
Aero uses the unofficial [TikTokLive](https://github.com/isaackogan/TikTokLive) web client every
three minutes. Availability depends on TikTok. Two offline checks reset the alert.

No TikTok account credentials are needed. Remove previous access tokens, refresh tokens and app
keys from your host. If you authorized an app solely for Aero, revoke its access in TikTok.
Old databases and backups can contain a previously rotated token. Keep them private.

## Community polls
An admin runs `/poll setup` and picks a text channel where Aero can view, send messages and send polls.
The first vote posts on the next minute check. New polls run for 24 hours and mention the configured `POLLS_ROLE_ID`.
On upgrade, the next post is due 24 hours after the previous poll. If overdue, one poll posts at the
next check. An existing vote retains its original Discord closing time and may overlap the first daily vote.
Aero saves the schedule in SQLite. Keep one bot instance running and persist the database across deploys.
After downtime Aero posts at most one overdue poll. Moving channels keeps the next scheduled time.

- `/poll queue` sets or replaces the next question. Separate two to five choices with `|`, e.g.
  `Survival | Skyblock | Parkour`. The override survives restarts and failed sends.
- `/poll unqueue` cancels the override. Automatic questions resume after a successful custom post.
- `/poll status` shows the channel, latest poll, next attempt and any delivery issue.
- `/poll results` shows vote totals. `/poll end` closes voting early. Both default to the last
  scheduled poll and accept an optional Aero poll message link, including an older overlapping vote.
- `/poll end pause:True` also pauses future posts. Otherwise the daily schedule stays unchanged.
- `/poll pause` stops future posts. Use `/poll resume` to continue in the saved channel.
- Gemini receives the last six poll questions to avoid repeats. If the key is missing, the service fails
  or the output fails validation, Aero picks a built-in question. Votes and chat history stay out of the prompt.

## FAQ and announcements
Set `QNA_REVIEW_CHANNEL_ID` to a staff-only channel. If Gemini is offline or uncertain, `/ask` routes
unmatched questions there. Answering saves the FAQ, replaces the pending card and attempts a DM.
Dismissal closes the card without adding an entry. Use `/faqremove` to remove an entry.

Use `/embed` for manual posts or supply a `brief` to send notes to Gemini. The draft is private.
Select **Edit announcement**, review the text and submit the form to post in the chosen channel.

## Gemini conversations and moderation searches

Use `/gemini` in the configured bot channel. Reply directly to your own latest Aero answer within
ten minutes for a contextual follow-up. Aero includes the previous question and answer in the next
request. The normal AI cooldown applies. Other members cannot continue your session.

Moderators can ask “Can you go through the server for swears?” in `/gemini` or as a follow-up
in that channel. This triggers a local keyword check. No chat history goes to Gemini for this scan.
Slash results are private. Follow-up results arrive by DM. If DMs are closed, use `/scan`.
Use `/scan` to select profanity, scam links or both, an optional text channel, and 1–200 messages
per channel (default 100). Aero checks up to 50 text channels readable by both parties, excludes
threads and bot authors, and returns a count and up to 15 links. Scans have a one-minute server
cooldown. They can miss matches or flag innocent messages and never apply moderation actions.

## Upgrading
Back up the database and keep your existing environment settings. Restart Aero to sync slash commands.
The renamed commands are `/faqadd`, `/faqremove`, `/ticketpanel`, `/giveawayreroll`,
`/outlast applypanel`, `/outlast seasonstart` and `/outlast useadvantage`.
Review any custom Discord command permissions after syncing.

## Private applicant conversations

- Use `/outlast interviews` to choose a regular channel such as #applications where the applicant and
  reviewer can view the channel, read message history and send messages in threads. Keep the review
  queue in a separate staff-only channel. Aero also needs Create Private Threads, Manage Threads and Embed Links.
- Select **Open interview** on a staff card and write a question. Aero invites the applicant and
  reviewer to a private thread. Staff with Manage Threads can also access it. Further questions
  reuse the thread. The application remains open. Either the applicant or staff can close the thread.
- Only the question goes into the interview. The full application stays in the review channel.
  Interview threads have no Gemini summary. Applicants can find their thread using `/outlast status`.
- Accept, Waitlist and Deny open a form for an optional applicant-facing message. Aero stores the decision
  and displays the message in DMs and private status. A moderator cannot review their own application.
- For existing cards without the interview button, use `/outlast review` to post an updated review.
  Use `/roles message:<ID>` to refresh the role panel in place.

## Revisiting Outlast decisions

**Open interview** comes first on new review cards and leaves the application undecided.
For an existing card use `/outlast review` to post the new controls. Admins can use
`/outlast reopen` with an applicant and a reason to return an accepted, denied or waitlisted
application to pending. The applicant receives the reason. This frees an accepted player's spot
and attempts to remove their contestant role. Eliminated players and participants in unresolved
votes are protected. Staff can check the five latest decisions with `/outlast history`.

## Running an Outlast season
1. Create a staff-only text channel. Deny View Channel to @everyone. Allow Aero and staff only.
   Configure `MOD_ROLE_ID` and `ADMIN_ROLE_ID` for custom staff roles. Run `/outlast reviews`
   with this channel. This saved choice overrides `OUTLAST_APPS_CHANNEL_ID`. Aero blocks a public
   channel or the same channel as the application panel.
2. Run `/outlast seasonstart` if needed, then `/outlast applypanel` in public #applications.
   To refresh an existing panel in place, supply its message ID in the optional `message` field.
   Use `/outlast applications enabled:False` to pause applications or True to reopen.
3. Staff can use `/outlast queue` and `/outlast review` to repost a pending or waitlisted application
   privately. Remove any old public copies separately. Staff choose **Accept**, **Waitlist** or **Deny**.
   Applicants receive a DM on submission and each decision, with `/outlast status` as a private fallback.
4. `/outlast episode` posts the Bottom-2 vote (duration like `24h`). One Discord vote each, final.
5. When it closes, run `/outlast tally`, combine it with your Google Form results yourself, then
   `/outlast eliminate`.
6. `/outlast crown` ends the season and rolls the winner's advantage. `/outlast useadvantage` spends it.

`OUTLAST_VOTE_MODE` sets whether a vote means **eliminate** (default) or **save**. Word your form to match.

## Moderation tools

- `/modnote` saves a staff-only note. `/modhistory` privately shows the five latest notes,
  active warning count, recent warnings and revocations, account age and timeout.
- `/unwarn` requires the member, warning ID and reason. The original warning and revocation remain
  in SQLite. `/untimeout` ends an active timeout early. Both attempt to DM the member.
- `/slowmode` accepts 0–21600 seconds. Zero turns it off. `/purge` skips pinned messages.
- Keep mod logs private. Aero skips logging if @everyone can view the destination. Check any
  additional channel overrides yourself. Use dedicated ping roles without staff permissions or private access.

## Permissions
- **Admin** (`ADMIN_ROLE_ID` or Manage Server): Outlast, FAQ, giveaway and panel commands.
- **Mod** (`MOD_ROLE_ID`, Moderate Members, or admin): review queue, tickets, `/embed`.
- Moderation commands need the matching Discord permission or the admin role. Discord hides them from
  people without the permission; override under **Server Settings > Integrations > Aero** if needed.

## Good to know
- Banned users can't reach the ticket button. For ban appeals, link an external form or an appeals server;
  the in-server appeal ticket suits warnings and timeouts.
- The anti-scam filter catches common patterns, not everything. Keep Discord's AutoMod on as well.
- Level-weighted giveaways give 1 entry, plus 1 per 5 levels, up to 6.
- `aero.db` holds all state; back it up. For 24/7 use, run under systemd, Docker or a process manager.

## Layout
```
bot.py  config.py
utils/  db, embeds, ui (errors), checks, helpers, gemini
cogs/   youtube, outlast, faq_ai, leveling, roles, moderation, embeds, tickets, giveaways, onboarding, stats, polls, tiktok, scans, guide
data/   rules, Outlast context, scam blocklist
tests/  smoke_test.py
```
