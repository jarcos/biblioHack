---
title: "biblioHack — Accounts and shelves"
h1: "Accounts and shelves"
tagline: "Registration, sessions, personal data and the Goodreads import"
---
The catalogue is public. An account adds libraries to follow, a shelf and
recommendations.

## Sign-up and sessions

- Registration asks for consent to the terms and the privacy policy, checks
  Cloudflare Turnstile and sends a verification email. Libraries can be chosen
  there or later.
- Login needs a verified email (`REQUIRE_VERIFIED_EMAIL_LOGIN`).
- Passwords are hashed with Argon2id. Email and reset tokens are stored hashed.
- A session is a random id in an `httpOnly` cookie; its data is in Redis for 30
  days. Redis has no volume of its own, so losing its container logs everyone out. When
  it runs out of memory it drops rate limits first, then sessions, and never a queued
  import (`volatile-ttl`).
- `REGISTRATION_ENABLED=false` closes registration.

The static site cannot check a session on the server: pages guard themselves in the
browser and the API answers 401. Endpoints that work both ways use
`get_optional_user`; private ones, `get_current_user`
(`identity/interfaces/http/dependencies.py`).

### Limits

| Action | Limit |
| --- | --- |
| Register | 5 per hour |
| Log in | 10 per 5 minutes |
| Ask for a password reset | 5 per hour |
| Use a verification or reset token | 10 per 5 minutes |
| Upload a shelf | 10 per hour |

If Redis is down, the limiter lets requests through.

## Personal data

We are the data controller. From `/account` a reader can download everything we
hold (`GET /api/account/export`) and delete the account with their password
(`DELETE /api/account`), which removes their rows and closes their sessions. Their
location is never sent to the server. Umami measures page views without the query
string or hash, because some links carry tokens. The public text is in `/privacy`;
change it when this changes.

## Shelf import

1. `POST /api/shelf/import` takes a Goodreads CSV (up to 5 MB and 10,000 books) and
   answers `202` with a job id.
2. `import-worker` (Dramatiq, one process, one thread) matches each book with the
   catalogue: ISBN-13, then title and author.
3. The web polls `GET /api/shelf/import/{job_id}`.

An import that is cut short, by a deploy for example, starts again when the worker boots.
One that takes over an hour, or is still unfinished after a day, is marked as failed.

Importing again updates the same entries and never duplicates them. Books without a
match stay on the shelf and count as taste. A daily job links those that have since
entered the catalogue and [asks the OPAC](catalogue-ingest.md#discovery) for the
rest, once per book even if several readers have it.

Another source, such as StoryGraph, would be a new parser; the rest stays the same.
From the command line: `bibliohack shelf import <csv> --user-email <email>`.
