# Invisibilia

[![CI](https://github.com/ElarizT/invisibilia/actions/workflows/ci.yml/badge.svg)](https://github.com/ElarizT/invisibilia/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/ElarizT/invisibilia?include_prereleases)](https://github.com/ElarizT/invisibilia/releases)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue)](LICENSE)
[![Contributions welcome](https://img.shields.io/badge/contributions-welcome-brightgreen)](CONTRIBUTING.md)
[![Open in GitHub Codespaces](https://img.shields.io/badge/Codespaces-open-black?logo=github)](https://codespaces.new/ElarizT/invisibilia)

**Self-hosted, open-source personal data removal.** Invisibilia asks data brokers to delete
what they hold about you, keeps track of every answer, reminds the ones that go quiet, and
asks again a few months later — the job that services like Incogni or DeleteMe charge a
subscription for, running on your own machine and sending from your own mailbox.

![Overview](docs/img/overview.png)

## What it does

- **Writes the legal request for you.** Pick where you live and the letter cites the right
  law: GDPR, UK GDPR, CCPA/CPRA, 18 other US state privacy laws, PIPEDA or LGPD, with a
  plain request everywhere else.
- **Knows who to write to.** Ships with all 625 companies in the official
  [California Data Broker Registry](https://cppa.ca.gov/data_broker_registry/), with the
  privacy contact each broker filed itself. Add any other company by hand.
- **Sends from your own address.** Requests go out through your mailbox (SMTP), a few at a
  time. Brokers answer you directly. No mailbox? Open each request in your mail app with one
  click instead.
- **Reads the replies.** With IMAP switched on, replies are matched to their request and
  sorted: deleted, no data held, wants more information, wants you to use a form, refused,
  bounced. Anything unclear is flagged for you instead of guessed.
- **Follows up.** When a broker misses its legal deadline it gets a reminder, then another.
  If it still says nothing, you get a ready-written complaint for the regulator.
- **Repeats.** Brokers buy fresh data constantly, so resolved requests are sent again every
  90 days (configurable).
- **Covers what email can't.** A short checklist of official tools for where you live:
  California's DROP, Global Privacy Control, OptOutPrescreen, Do Not Call lists and more.
- **Handles a household.** Several profiles in one dashboard, including people you act for
  with their permission.

You approve every email before it is sent unless you switch that off.

![A request](docs/img/request.png)

## What it does not do

Being straightforward about the gaps compared with a commercial service:

- **It does not fill in web forms.** Some brokers, especially people-search sites, only
  accept opt-outs through their own form or make you click a confirmation link. Invisibilia
  tells you when a broker says so and links to its opt-out page; you do that step yourself.
- **It does not scan broker sites** to check whether you are listed. It asks every broker
  you select and records what they say.
- **It is not your lawyer or agent.** Requests are sent in your name from your address.
  Nothing here is legal advice.
- **The bundled list is US-centred.** It is the California registry. Many of those brokers
  operate worldwide and must honour GDPR requests, but local brokers elsewhere need to be
  added by hand for now.

Invisibilia is an independent project and is not affiliated with Incogni, Surfshark or any
data-removal company.

## Quick start

### Docker

```bash
docker run -d --name invisibilia -p 127.0.0.1:8480:8480 \
  -v invisibilia-data:/data ghcr.io/elarizt/invisibilia:latest
```

Or build it from source with Compose:

```bash
git clone https://github.com/ElarizT/invisibilia.git
cd invisibilia
docker compose up -d
```

Open <http://localhost:8480>, choose a password, and follow the three steps on screen.

### Python (3.11 or newer)

```bash
pip install invisibilia
invisibilia serve
```

Data lives in `~/.invisibilia` (or `--data-dir`, or the Docker volume).

### Just looking?

After the `pip install` above:

```bash
invisibilia --data-dir ./demo demo
invisibilia --data-dir ./demo serve
```

Or with Docker, in a container that is deleted when you stop it:

```bash
docker run --rm -p 127.0.0.1:8480:8480 ghcr.io/elarizt/invisibilia:latest \
  sh -c "invisibilia demo && invisibilia serve"
```

Open <http://localhost:8480> and choose any password. The demo has a fictional person and a
campaign in progress, and never connects to a mail server.

## Connecting your mailbox

Under **Settings → Your mailbox**, enter your provider's SMTP details to send, and
optionally IMAP details to read replies. Most providers require an **app password** rather
than your normal password (for Gmail: `smtp.gmail.com`, port 587, STARTTLS and
`imap.gmail.com`, port 993, with an app password from your Google account).

Tips:

- A separate address or alias just for these requests keeps replies out of your main inbox.
- The default pace is 40 emails a day, one a minute. Raise it carefully: a burst of similar
  emails can get an address rate-limited by its provider.
- IMAP access is read-only. Nothing is marked as read, moved or deleted, and only replies
  that match one of your requests are ever stored.

## How it works

```
profile ──► letter (law chosen by residence) ──► your approval ──► your mailbox ──► broker
                                                                                       │
   repeat after 90 days ◄── resolved ◄── reply classified ◄── your inbox ◄─────────────┘
                              │
                              └─ no reply by the deadline ──► reminder ×2 ──► complaint draft
```

A background loop runs every 30 seconds and does whatever is due. More detail in
[docs/how-it-works.md](docs/how-it-works.md).

## Your data

- Profiles, email bodies and mail passwords are **encrypted at rest**; the key is a separate
  file (or environment variable), so a copy of the database alone is unreadable.
- The dashboard makes **no outbound connections** except to the mail server you configure.
  No analytics, no CDN, no fonts, no update checks.
- Each letter contains only the details you chose to disclose, and tells the broker to use
  them for nothing but the request.
- Export everything as JSON, or delete everything, from Settings.
- Export the Requests page as CSV, for a spreadsheet.

Read [docs/security.md](docs/security.md) before exposing the dashboard beyond your own
machine.

![Brokers](docs/img/brokers.png)

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `INVISIBILIA_DATA_DIR` | `~/.invisibilia` | Where the database and key file live |
| `INVISIBILIA_HOST` | `127.0.0.1` | Address to listen on |
| `INVISIBILIA_PORT` | `8480` | Port to listen on |
| `INVISIBILIA_SECRET_KEY` | *(key file)* | Passphrase to derive the encryption key from, instead of `secret.key` |
| `INVISIBILIA_SECURE_COOKIES` | `0` | Set to `1` when served over HTTPS |
| `INVISIBILIA_SCHEDULER` | `1` | Set to `0` to disable the background loop and run `invisibilia tick` from cron instead |
| `INVISIBILIA_TICK_SECONDS` | `30` | How often the background loop runs |

Command line:

```
invisibilia serve              run the dashboard
invisibilia tick               send what is due and check for replies once
invisibilia demo               fill an empty instance with fictional data
invisibilia reset-password     set a new dashboard password
invisibilia export [file]      write all stored data as JSON
invisibilia registry import    update the broker list from an official registry CSV
```

## Documentation

- [How it works](docs/how-it-works.md): request lifecycle, reply matching, classification
- [Security and privacy](docs/security.md): threat model, encryption, deployment
- [Laws and letters](docs/legal.md): which law is cited where, and the limits
- [The broker list](docs/brokers.md): where it comes from and how to update it
- [Contributing](CONTRIBUTING.md) · [Roadmap](ROADMAP.md) · [Changelog](CHANGELOG.md) · [Security policy](SECURITY.md)

## Roadmap

- Broker lists for other jurisdictions (Vermont, Texas and Oregon registries; EU sources)
- Letters in languages other than English
- Assisted web-form opt-outs for the people-search sites that refuse email
- One mailbox per profile
- Signed authorisation letters for requests made on someone else's behalf

More in [ROADMAP.md](ROADMAP.md).

## Contributing

Invisibilia gets better with every country, broker and reply people add, and much of that
needs no code:

- **Know your country's privacy law?** Help cite it properly
  ([law or letter wording](https://github.com/ElarizT/invisibilia/issues/new?template=jurisdiction.yml)).
- **Got a broker reply that was sorted wrongly?** Redact it and
  [share it](https://github.com/ElarizT/invisibilia/issues/new?template=misclassified-reply.yml);
  it becomes a test case.
- **A broker's address bounced?**
  [Report it with the correct source](https://github.com/ElarizT/invisibilia/issues/new?template=broker.yml).
- **Write Python?** Start with a
  [good first issue](https://github.com/ElarizT/invisibilia/issues?q=is%3Aopen+label%3A%22good+first+issue%22),
  or open the repository in [Codespaces](https://codespaces.new/ElarizT/invisibilia) to get a
  running demo with no setup.

See [CONTRIBUTING.md](CONTRIBUTING.md) and the [code of conduct](CODE_OF_CONDUCT.md). Questions
are welcome in [Discussions](https://github.com/ElarizT/invisibilia/discussions). Security
problems: see [SECURITY.md](SECURITY.md).

## Licence

Code: [MIT](LICENSE). The bundled broker list is derived from a public record published by
the California Privacy Protection Agency; see [docs/brokers.md](docs/brokers.md).
