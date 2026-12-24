# Church Event System: Requirements

Status: round 3. The first version is built (see README.md). Section 13 lists the decisions made so far and what is still open.

## 1. Goal

Replace the quarterly "send in your event list and flyers, then wait" process with one app where:

- each church submits its events for the coming quarter before the deadline,
- flyers are uploaded and reviewed in the same place, and handed to the graphic designer when they need changes,
- everyone can see one shared calendar for the region, so no more than 2 events land on the same day,
- the regional events rep and the overseer see every church's events and their status, and can download the report.

The app runs on our own Zima server. All data (database and flyer files) is stored on that server.

## 2. Region and churches

Northern region, 5 churches to start:

- Santiago
- La Vega
- Moca
- Jarabacoa
- Puerto Plata

Admins can add churches (or deactivate them) from Settings. Users, events and reports are all linked to a church. The system supports more than one region later if needed.

## 3. Roles

| Role | Scope | Can do |
|---|---|---|
| **Church Events Rep** | Their church | Create and edit their church's events, upload flyers, submit the quarter, request changes to approved events |
| **Church Leader** | Their church | Everything the Church Events Rep can do, plus see their church's history **[?] sign-off before submitting?** |
| **Regional Events Rep** | Whole region | See every church's events, approve or decline events, move dates (no re-approval needed), override the 2-per-day limit, manage quarters and deadlines |
| **Overseer** | Whole region | Review and approve flyers, approve events, move dates (no re-approval needed), override the 2-per-day limit, download reports |
| **Graphic Designer** | Flyers sent to them | See flyers that need changes along with the overseer's notes, upload the corrected version |
| **Admin** | Whole system | Create and deactivate users, assign roles and churches, add churches, edit event types **[?] who is admin: Regional Rep, Overseer, or both?** |
| **Viewer** | Read only | See the calendar of approved events **[?] do members need a login, or is it a public link?** |

One person can hold more than one role.

## 4. Quarterly cycle

```
Regional rep opens the quarter's submission window
            │
            ▼
Churches add events (Draft) ── calendar check: max 2 per day across the region
            │
            ▼
Church submits the quarter (Submitted)
            │
            ▼
Event review by the Regional Rep / Overseer ──► Approved / Changes requested / Declined
            │
            ▼
Flyer upload (due at least 1–2 weeks before the event)
            │
            ▼
Overseer reviews the flyer
     ├── Approved ───────────────────────────────► Event is READY
     └── Needs adjustment ──► Graphic Designer fixes it and uploads the new version
                                       └──► back to the Overseer [?]
```

- **Submission window:** the regional rep sets an open date and a deadline for each quarter.
- **Reminders:** sent to churches that haven't submitted, before the deadline.
- **Late submissions:** marked **Late**. The regional rep or overseer decides whether to accept them.

## 5. Calendar rule: max 2 events per day, across the whole region

- When someone picks a date, the form shows what is already booked across the region that day.
- If the day already has 2 events, the church **cannot submit** that event.
- The Regional Events Rep or the Overseer can **override** the limit to approve a 3rd (or later) event. The override is logged with the name of the person who made it and their reason.
- Submitted and approved events count toward the limit. Drafts don't.

## 6. Flyer rules

- A flyer can be uploaded at submission time or later.
- **Due date:** at least 1–2 weeks before the event. **[?]** Proposed: a reminder 3 weeks before, a warning at 2 weeks, and the event is flagged **Flyer overdue** at 1 week.
- **Statuses:** Not uploaded → Pending overseer review → Approved, or Pending overseer review → Sent to designer (with notes) → Designer uploaded a revision → Pending overseer review **[?]** → Approved
- Every version of a flyer is kept, so you can see what changed.

## 7. Changes after approval

| Who changes the event | Result |
|---|---|
| Regional Events Rep or Overseer | The change applies right away. No re-approval. The church is notified. |
| The church (Rep or Leader) | Becomes a **change request**. The Regional Events Rep and the Overseer are notified and approve or decline it. The approved version stays in place until they decide. |

Cancellations follow the same rule. The calendar limit is checked again whenever a date moves.

## 8. Event fields

| Field | Required | Notes |
|---|---|---|
| Title | Yes | |
| Type | Yes | Bible social, Seminar, Cleanup, Blood donation, Youth, Outreach, Other (Admin can edit the list) |
| Church | Yes | Filled in automatically from the user's account |
| Date and start/end time | Yes | |
| Location / address | Yes | |
| Description | Yes | |
| Contact person and phone | Yes | |
| Needs support from other churches? | No | Yes/no plus notes |
| Expected attendance | No | |
| Flyer | Before the flyer due date | Image or PDF |

## 9. Reports

- The Overseer (and the Regional Rep) can download the quarter's report, filtered by church, status and event type.
- **Format:** Excel and/or PDF **[?]**
- Contents: every event, its status, flyer status, dates, contact and who approved it.

## 10. Screens (MVP)

1. **Log in**
2. **My church's quarter**: event list, statuses, deadline countdown, "Submit quarter" button
3. **Event form**: with the calendar check built in
4. **Shared calendar**: month view of the whole region, color-coded by church or status
5. **Flyer review** (Overseer): preview, then Approve, or send to the designer with notes
6. **Designer queue** (Graphic Designer): flyers that need changes, the notes, a box to upload the revision
7. **Regional dashboard**: each church's submitted/late/missing status, approvals, change requests, overrides, report download
8. **Settings** (Admin): users and roles, churches, event types, quarters and deadlines

## 11. Hosting: self-hosted on the Zima server

- Shipped as a **Docker Compose** app (ZimaOS runs Docker apps natively):
  - `app`: the web app (Next.js, works on phones)
  - `db`: PostgreSQL, data saved to a volume on the Zima server
  - flyer files saved to a folder on the Zima server
- Logins are handled by the app itself, with passwords stored hashed. No outside service holds the data.
- **Backups:** a nightly database dump and a copy of the flyer folder to another drive. **[?]**
- **Access from outside the house/church:** to share one link with everyone, the server must be reachable from the internet over HTTPS. Options: Cloudflare Tunnel (free; needs a domain), Tailscale Funnel, or port-forwarding with a domain. **[?]**

## 12. Build phases

1. **MVP**: users and roles, churches, events and quarterly submission, the calendar rule and overrides, flyer review and designer handoff, change requests, regional dashboard, report download, Docker setup for Zima
2. **Next**: email/WhatsApp notifications and reminders, volunteer sign-ups for events that need support
3. **Later**: post-event reports (attendance, photos), history across years

## 13. Decisions (round 3)

| Topic | Decision |
|---|---|
| Fixed flyer from the designer | Goes back to the Overseer for the final OK. A setting can make it automatic. |
| Who approves events | The Regional Events Rep **or** the Overseer. Either one is enough. |
| Who submits | The Church Leader **or** the Church Events Rep. No extra sign-off needed. |
| Flyer timing | Target: 2 weeks before the event. Final deadline: 1 week before. After the deadline the event is flagged as late, not blocked. |
| Language | Spanish and English, with a switch. Spanish is the default. |
| Notifications | In the app for now. WhatsApp group messages are a later project. |
| Admin | The Regional Events Rep (with "can manage users and settings" turned on) and a Tech Admin |
| Members | A public calendar link with no login |
| Reports | Excel and PDF |
| Hosting | Docker on the Zima server, shared through Tailscale (Serve or Funnel) |
| Quarters | Calendar quarters. Submissions due 2 weeks before the quarter starts. |
| Daily limit | 2 per day across the whole region. A church can ask for an exception; a reviewer approves it. |
| Ease of use | Big buttons, a to-do list on the home screen, a step tracker on each event, a live "is this day free?" check, and confirmation before anything is deleted |

## 14. Decisions (round 4)

| Topic | Decision |
|---|---|
| Who reviews flyers | The Overseer **or** the Regional Events Rep. Either one can approve or send to the designer. |
| Public calendar | Public, with no contact phone numbers |
| WhatsApp (later) | One group chat for the whole region |
| Email | Built but **off**. When ready, an admin enters the Regional Events Rep's email in Settings → Email reminders, turns it on, and sends a test. |

## 15. Post-event reports (round 6)

After an approved event has happened, the church (the Leader or the Events Rep) fills in a report. The questions depend on the event type.

| Field | Bible social (full report) | Other events (blood drive, cleanup, …) |
|---|---|---|
| Church of God members who attended | ✔ | ✔ |
| Supporters from other churches + which churches | ✔ | ✔ |
| Members who supported (teaching, back office…) | ✔ | — |
| Fruits | ✔ | — |
| Bible studies | ✔ | — |
| Invites (its own category) | ✔ | ✔ |
| Cost of the event (RD$) | ✔ | ✔ |
| **Fragrance**: testimonies, or something nice that happened | ✔ | ✔ |
| Photos (up to 12) | ✔ | ✔ |

- Admins choose which event types use the full report (Settings → Event types → "uses the full report"). "Bible social" is turned on from the start.
- The church can save the report and finish it later. When they press **Send report**, the Regional Events Rep and the Overseer are notified.
- Once sent, the report is locked. A reviewer can send it back for corrections with a comment.
- **After the event** page: each event in the quarter with its report status (sent / started / missing), plus totals for the region or for one church.
- The Excel download has a second sheet with every report and the totals.
- Email reminders (when email is on): the day after the event, and again one week later, if the report hasn't been sent.
- Photos are private: only that church and the regional team can see them.

- Settings → Event types has an on/off switch, **Full report**, for each type. Bible socials and Seminars are on from the start.

## 16. Calendar slideshow (round 7)

Under the month calendar (both the public calendar and the leaders' calendar) there is a slideshow of the **approved** events for the rest of this week and next week:

- each slide shows the flyer (once approved), the event name, church, type, day, time and place, with a "This week" / "Next week" / "Today!" label
- **Invite on WhatsApp**: opens WhatsApp with a ready-made invitation (name, date, time, place and a link to the event)
- **Save flyer**: downloads the flyer so it can be forwarded
- the slides move on their own every 7 seconds and stop while someone is touching them; people can also swipe or use the arrows
- the page refreshes itself every 5 minutes, so new approvals and changes show up without anyone pressing refresh

## 17. Review and upgrade (round 8)

**Fixed:** a placeholder secret key is now refused (and a key is created automatically), the login locks after 5 wrong passwords, the Django admin is off by default, a day-limit exception no longer follows an event to a new date, two churches can't take the last spot at the same moment, other churches' pending events stay private in the "is this day free?" check, and uploaded pictures are checked.

**Faster:** small preview copies of flyers and photos, browser caching, emails sent in the background.

**Easier setup:** a first-time setup screen with a setup code, one setting (`APP_URL`), a health check, a separate backup folder, GitHub building a ready-made app image after the tests pass, a ZimaOS install file, optional automatic updates, and Dependabot.

**Look:** a consistent icon set instead of emoji, the Inter font, an app name, logo and main color set in Settings, dark mode, installing to the phone's home screen (with an offline page), and TV mode.

**New:** a calendar subscription link (Google, Apple, Outlook), and "Copy this event" with the option to reuse the flyer.

## 18. Revamp (round 9)

- Everything in four tabs: Home (a to-do list), Calendar, Events, Results.
- Monthly, quarterly or yearly submission; every page can be viewed by month, quarter or year.
- 21 event types with icons, templates, and the same event on several dates.
- The form asks what the event needs: a flyer or invitation (upload it or have it made), help from other churches, the media team, funds (patrocinio). Teams are told when the event is approved.
- New jobs: media team, funds. One person can have several.
- The Regional Rep and the Overseer can add events themselves.
- Two-way calendar sync, tested with Church Board.

## 19. Faster and customizable (round 10)

- Bible socials are approved automatically (free day, no funds). Big events and events asking for funds are for the Overseer.
- Approve many events on one page; reminders when something waits too long.
- Each event type is a recipe: usual needs, own questions, results, who approves. Templates can be made and edited. Days can be blocked.
- Phone notifications on Android and iPhone, with the ntfy app as a second way.
- Invite links, so people choose their own password.

## 20. Baptizer (round 11)

- When the Overseer approves an event, they choose who baptizes: a person with an account, another name, or "No baptizer available".
- The baptizer is notified, sees the event on Home, and is reminded two days before. They're also told if it changes, is cancelled, or someone else is chosen. The church sees who it is.
- If the Regional Events Rep approves, the Overseer is asked to choose. Without an Overseer, the Rep chooses. Events approved automatically don't ask, but the Overseer can still choose on the event's page.
- New job: Baptizer. Anyone else can have it too, with the "also baptizes" box.

## 21. Later (not now)

1. WhatsApp group messages (automatic posts to the region's group).
2. QR code for the public calendar.
3. Volunteer sign-up for events that need help.
