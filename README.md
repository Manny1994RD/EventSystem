# Church Events / Eventos de la Iglesia

A web app for planning each quarter's church events across the region. It works on any phone or computer, and nobody has to install anything.

## Four tabs

| Tab | What it's for |
|---|---|
| **Home** | Your to-do list. Every task opens the right place with one tap. |
| **Calendar** | This month and the next ones: every church's events, plus the other calendars you connect. |
| **Events** | What each church has planned for a month, quarter or year, and its status. |
| **Results** | How the events went: attendance, fruits, Bible studies, invites, cost and testimonies, with Excel and PDF. |

## How it works

1. **The church adds an event** in four short steps: what, when, needs, send. It can start from a **template**, and one form can add the same event on several dates.
2. **The Regional Events Rep or the Overseer approves it** (or asks for changes). Several can be approved together on one page.
   - **Routine events**, such as Bible socials, are approved automatically when the day is free and they don't ask for funds.
   - **Big events, and any event that asks for funds,** are approved by the Overseer.
   - Events they add themselves are approved right away, if they could approve them anyway.
3. **The teams are told automatically**, only for what the event asked for:
   - **Flyer or invitation:** the church uploads it, or asks the Graphic Designer to make it. The Regional Rep or Overseer gives the final OK, or sends it back to the designer with notes.
   - **Media team** (photos, video, live stream, sound): each member answers "I can go" or "I can't", and the team is picked from there.
   - **Funds (patrocinio):** the person in charge sends the form, the church returns it filled in, and the funds are approved or declined. Upload your usual form in Settings → Rules and it goes out by itself.
   - **Help from other churches:** the other churches are notified and see it on their Home, with who to call.
4. **It shows on the calendars**, and in Church Board if it's connected.
5. **After the event the church fills in the results**, which add up per church and per period.

If nobody has a job yet (for example, no designer), its tasks go to the Regional Rep and the Overseer.

## Make it yours (Settings)

- **Event types:** for each one, choose what it usually needs, how long it lasts, whether it must have a flyer, which results to ask for and who approves it. Add **your own questions** ("How many people donated blood?"); number answers add up in Results.
- **Who approves what:** one page to choose, for each event type, Automatic, Rep or Overseer, or Overseer only (big events). The Overseer can open it from My account.
- **Templates:** make one from scratch, or save an event you do often.
- **Deadlines and blocked days:** close days for feasts or regional meetings.
- **Media team:** edit the list of what it can do.

## Notifications on phones

Each person turns them on in **My account → Notifications on my phone**.

- **Android:** open the app in Chrome, choose **Install app** in its menu, then press **Turn on notifications**.
- **iPhone (iOS 16.4 or newer):** in Safari, press Share → **Add to Home Screen**, open the app from its icon, then press **Turn on notifications**.
- **If that doesn't work:** the free **ntfy** app. The page gives each person a secret channel to paste into it. These messages (event name, church and date) pass through ntfy.sh.

The app must be opened with its `https://` address, and the server needs internet. When something waits more than 3 days (you can change it), the right person is reminded.

## Adding people

In **Settings → Users → Add a user**, leave the password empty. You get a link to send by WhatsApp, and the person chooses their own password. The same link helps when somebody forgets it. It works once, for a week.

## Rules (all can be changed in Settings)

- Churches send their events every **month, quarter or year**. The default is every quarter, due 2 weeks before it starts. Later ones are marked "late".
- At most **2 events per day** in the whole region. A church can ask for an exception.
- Flyers are due 2 weeks before the event, 1 week at the latest.
- If the Regional Rep or the Overseer moves an event, it applies right away. If a church asks to change an approved event, they decide.

## Also included

- **Public calendar** at `/public/` (no login) with a slideshow and an **Invite on WhatsApp** button, and **TV mode** at `/public/tv/`.
- **Phone calendars:** members can add the events to Google, Apple or Outlook.
- Spanish and English (each person chooses in My account), dark mode, your own name, logo and color, and "Add to Home Screen".

## Roles

| Role | Can do |
|---|---|
| Church Leader / Church Events Rep | Add and send their church's events, flyers, sponsorship forms and results |
| Regional Events Rep / Overseer | Approve everything, add events for any church, allow exceptions, see all results |
| Graphic Designer | Make and fix flyers and invitations |
| Media Team | Say who can go, and pick the team for each event |
| Funds / Sponsorship | Send the patrocinio form and approve the funds |
| Baptizer | Gets a notification and a reminder for each event the Overseer assigns to them |
| Tech Admin | Manage the system |

One person can do several jobs: tick the **"also"** boxes on their user. Anyone with **"can manage users and settings"** can open Settings.

## Connecting Church Board (and other calendars)

Open **Settings → Connected calendars**.

- **Our events in Church Board:** copy the link shown there. In Church Board's admin page, choose **Calendars → + Add a calendar**, paste it and save. If both apps run on the same Zima server you can also use `http://<zima-ip>:8000/calendar.ics`.
- **Google Calendar here:** press **Add a calendar** and paste the same iCal link you use in Church Board. Services and holidays then show next to the events, so nobody plans on top of them. They don't use up the 2 events per day, private events are never shown, and they stay off the public calendar unless you allow it.

Calendars are read again every 15 minutes.

## Installing on the Zima server

Every time code is pushed to GitHub, a ready-made app image is built automatically (`ghcr.io/manny1994rd/eventsystem`). The Zima server just downloads it, so nothing gets built on the server.

> **One-time step on GitHub:** after the first build finishes (the **Actions** tab shows a green check), go to your GitHub profile → **Packages** → **eventsystem** → **Package settings**, and change the visibility to **Public**. Then the Zima server can download it without a GitHub login.

### Option A: from the ZimaOS dashboard (no terminal)

1. Open **App Store** → **+** (top right) → **Install a customized app** → **Import**.
2. Paste the contents of [`zimaos/church-events.yml`](zimaos/church-events.yml).
3. Change `APP_URL` to your Tailscale address (for example `https://zima.your-tailnet.ts.net`), then press **Install**.

### Option B: with a terminal

```sh
git clone https://github.com/Manny1994RD/EventSystem.git
cd EventSystem
cp .env.example .env
nano .env          # only APP_URL is required
docker compose up -d
```

### Sharing it through Tailscale

- **Tailscale Funnel** opens the app to anyone with the link. Church members need this for the public calendar:
  `tailscale funnel --bg 8000`
- **Tailscale Serve** only lets devices on your tailnet open it:
  `tailscale serve --bg 8000`

`APP_URL` must be the address Tailscale shows you, with `https://` in front.

### The first time you open it

1. The app asks for a **setup code**. You'll find it in the file `setup-code.txt` in the data folder (in ZimaOS: **Files** → `AppData/church-events/data`), or in the app's log (`docker compose logs app`).
2. Enter the code, then create your admin account.
3. The app starts with the 5 churches (Santiago, La Vega, Moca, Jarabacoa, Puerto Plata) and the event types already set up.
4. Go to **Users → Add a user** and create each person. Pick their role and their church, and give them a password.
5. Send everyone the link. Church members get the public calendar: `https://<your address>/public/`

A secret key is created automatically and kept in the data folder.

### Turning on email reminders

Email is off at first. When you're ready:

1. Log in as an admin and go to **Settings → Email reminders**.
2. Enter the email to send from (for example the Regional Events Rep's Gmail).
3. For Gmail, turn on 2-step verification on that account, create an "app password" at myaccount.google.com/apppasswords, and paste it into the password box.
4. Turn on **send emails**, then press **Save and send me a test email**.

Reminders go out once a day:

- 14, 7, 2 and 0 days before the quarter deadline, to churches that haven't sent everything.
- On each flyer's due date and final deadline.

You can also choose to email every notification. People only get emails if their account has an email address.

### Data and backups

- `DATA_PATH` (default `/DATA/AppData/church-events/data`): the database (`db.sqlite3`), the flyers and photos (`media/`) and the secret key.
- `BACKUP_PATH` (default `/DATA/AppData/church-events/backups`): one backup per day, keeping the last 14. **Point this at a different drive** (for example a USB disk) so a broken disk doesn't take the backups with it.

The `scheduler` container reads the other calendars, makes the backups and sends the reminders every morning. The app also makes a backup by itself before an update changes the database. ZimaOS shows each container's health (the app has a built-in health check), and restarts it if it stops.

To restore a backup: stop the app, extract the backup file into `DATA_PATH`, then start the app again.

### Updating

```sh
docker compose pull && docker compose up -d
```

In ZimaOS you can also open the app's settings and press **Update** (or **Rebuild**). To update automatically every night, turn on the `updater` service at the bottom of `docker-compose.yml`.

### Security built in

- After 5 wrong passwords, that account is locked for 15 minutes.
- Django's low-level admin (`/tech-admin/`) is **off** by default. To use it for a while, add `TECH_ADMIN_ENABLED=1` to `.env` and restart. Only superusers can open it.
- Only the person with the setup code can create the first admin account.
- Uploaded pictures are checked to make sure they really are pictures.
- Every push to GitHub runs all the tests first. Dependabot opens update requests for security fixes. Django stays on version 5.2, which gets security fixes until April 2028.

## Development

```sh
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt
export DEBUG=1
python manage.py migrate
python manage.py load_demo      # demo users; every password is demo12345
python manage.py runserver
```

The demo users are `regional`, `overseer`, `designer`, `rep.santiago`, `leader.lavega`, and so on.

- Tests: `python manage.py test`
- Translations: after changing any text, run `python manage.py makemessages -l es`, fill in the new entries in `locale/es/LC_MESSAGES/django.po`, then run `python manage.py compilemessages`.
