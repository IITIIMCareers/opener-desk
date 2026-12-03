# Cadre

Instagram creators sign up in under a minute, see what their profile is worth to brands, and join your
roster. You pitch them to brands and pay them yourselves.

**The flow.** A creator arrives from a link (`/join?ig=theirhandle`) with the handle already filled in.
They confirm it, pick a category, leave a WhatsApp number or email, and tick consent. They then approve
read-only access on Instagram. We read their real views, reach and engagement and show a rate card.

## Try it in two minutes (no Instagram setup)

```
./run_mac_linux.sh        # Windows: run_windows.bat
```

The first run creates `.env` with `DEMO_MODE=1`. Run it again, open http://localhost:8000 and press
"Try it with sample data". To see the creator list, set `ADMIN_KEY` in `.env` and open `/admin`.
Tests: `pip install pytest && pytest`.

## Instagram connection (Instagram API with Instagram Login)

Creators sign in with Instagram itself. **No Facebook Login and no Facebook Page.** They need a **Business or
Creator** account (free to switch); personal accounts can't be read by any app, so they use the screenshot or
type-your-numbers option instead.

**Meta dashboard setup**

1. Your Meta app must be a *Business* type app with the *Instagram* product (use case *Manage messaging & content
   on Instagram*). Open *Instagram > API setup with Instagram login*. If that page says it is "not available for
   newer apps", create a new Business app: Meta only offers this route on apps that have it.
2. Under *Business login settings* add the OAuth redirect URI `BASE_URL/auth/instagram/callback` (exact match).
3. Permissions: `instagram_business_basic` and `instagram_business_manage_insights`.
4. Copy the **Instagram app ID** and **Instagram app secret** into `IG_LOGIN_APP_ID` and `IG_LOGIN_APP_SECRET`.
5. Set `TOKEN_ENCRYPTION_KEY` (24+ random characters; Render's `render.yaml` generates one) and redeploy.
6. Add each tester under *App roles > Roles* as an Instagram tester and accept the invite in Instagram
   (Settings > Apps and websites > Tester invites). **Before the public can connect you need App Review**
   (advanced access to both permissions, privacy policy at `/privacy`, data deletion, business verification).

**What happens when a creator connects**

`/auth/instagram/callback` exchanges the code for a short-lived token, immediately swaps it for a 60-day token,
reads the profile, recent media and insights, scores the account, and stores everything for that creator.

- Account: username, ID, account type, followers, following, media count; per-day totals of reach, views,
  accounts engaged, interactions, likes, comments, shares and saves (last 30 days, filled in as you refresh);
  follower demographics (age, gender, country, city) when the account has 100+ followers.
- Each post and Reel: views, reach, likes, comments, shares, saves, total interactions and, for Reels, average
  and total watch time. Stories aren't synced (their insights expire after 24 hours).
- **Nothing is invented.** A metric Instagram doesn't return for an account or media type has no row, shows as
  "n/a" on the dashboard, and is listed under "Not provided by Instagram for your account".
- History: one snapshot a day of follower and post metrics, so growth shows up over time. The dashboard compares
  any date range with the equal-length range before it.

**Tokens**

- Stored encrypted (Fernet, key from `TOKEN_ENCRYPTION_KEY`) in `ig_accounts.token_enc`. No API response, log line
  or page ever contains a token. The creator key travels in an `X-Creator-Key` header (not the URL) on the
  Instagram routes.
- Refreshed automatically: when a creator presses Refresh, or from a daily job that calls
  `POST /api/admin/instagram/refresh-tokens` with your `X-Admin-Key` (see the commented cron block in
  `render.yaml`). Instagram only refreshes tokens that are 24+ hours old and not yet expired.
- Expired or revoked (Instagram error 190): the connection is marked `reauth_required` and the dashboard shows a
  Reconnect link. Rate limits are reported as "try again later" and are not treated as expiry.
- **Disconnect** (dashboard button, `DELETE /api/creators/{id}/instagram`) deletes the token and all synced
  Instagram data; the valuation card stays, marked self-reported. Deleting the creator deletes everything.

**Routes**

| Route | Purpose |
|---|---|
| `GET /auth/instagram/callback` | OAuth callback, first sync |
| `GET /api/creators/{id}/instagram?from=&to=` | Account, metrics for the range and the one before, daily series, demographics, posts, history |
| `POST /api/creators/{id}/instagram/sync` | Manual refresh (30-second minimum gap) |
| `DELETE /api/creators/{id}/instagram` | Disconnect |
| `POST /api/admin/instagram/refresh-tokens` | Scheduled token upkeep (admin key) |

The three `/api/creators/...` routes need that creator's private key; a creator can never read another's data.

## How the profile value works

Two outputs: the **V Score** (V for viral; 0 to 100, how well an account's content travels for its size) and
**fair rates in rupees**. All of it is in `scoring.py`, and every constant is in `CONFIG`.

| Signal | Weight | Measured as |
|---|---|---|
| Views | 30% | median reel views / followers |
| Engagement | 20% | likes, comments, saves, shares / reach |
| Audience size | 15% | followers, log scale |
| Reach | 15% | median post reach / followers |
| Consistency | 12% | posts per week, and how steady views are |
| Recent activity | 8% | days since last post |

Medians are used so one viral post can't inflate the number. Reel rate:

`expected views / 1000 x ₹400 x category multiplier x quality (0.6 to 1.4, from the V Score)`

Views above 3x followers aren't paid for. Typed-in numbers get a 20% haircut. Post, story set, bundle
and UGC rates are derived from the reel rate; UGC is priced on quality, not audience. The range shown is
roughly -20% to +30% around the midpoint.

**The ₹400 CPM, the category multipliers and the deliverable ratios are starting assumptions, not market
data.** Calibrate them against your first 10 to 20 real deals before telling creators these are fair
rates. The UI says "estimated" for that reason.

## Prefilled links

- `/join?ig=maya.makes` or `/join?ig=https://instagram.com/maya.makes?igsh=...`
  (also accepted: `u`, `link`, `handle`, `url`). `&cat=beauty` preselects the category and
  `&ref=batch1` tags where the creator came from.
- Build these in `/admin` ("Outreach link"). Instagram doesn't tell a website who tapped a link, so the
  handle has to be in the link you send, or the creator pastes it. Instagram's own sign-in is the proof
  of identity: we always save the username Instagram returns and flag it if it differs from what was typed.
- Short share links (`instagram.com/s/...`) can't be read; the creator is asked for the profile link instead.

## Deploy

`render.yaml` deploys to Render on a paid plan with a persistent disk, because records live in a SQLite
file. **On Render's free plan that file is wiped on every deploy and restart.** Move to Postgres once you
outgrow one server (`db.py` is the only file to change).

## Privacy and data

- Instagram access tokens are stored encrypted (see above), never returned by the API and never logged. Treat
  `TOKEN_ENCRYPTION_KEY` and the database file as secrets.
- A creator's rate card sits behind a long random link; only its hash is stored. Responses send
  `Referrer-Policy: no-referrer` so the link isn't leaked to other sites.
- Creators can delete their record from the dashboard. Contact details are visible only with `ADMIN_KEY`.
- You're collecting personal data in India: have the privacy text reviewed (DPDP Act) and set a retention period.

## Not built yet

Brand-side listing and matching, deal and contract tracking, payouts (and the TDS/GST handling that goes
with them), scheduled re-scoring, audience demographics, and deeper fake-follower detection. The admin
flags (`low_engagement`, `views_above_followers`, `inactive`, ...) are heuristics, not proof.


## Brand campaigns and payouts

Open `/admin/campaigns` (same admin key) to add campaigns: brand, category, deliverable, budget per creator,
minimum followers and minimum V Score. Every creator's V Score page then shows the open campaigns they
qualify for, with an estimated payout (their rate for that deliverable, capped at your budget). New campaigns
appear for existing creators automatically.

## Accounts and roles (Phase 1 foundation)

New, additive layer. V Score and its SQLite data are untouched; accounts live in Postgres.

- Turn on: set `DATABASE_URL`, run `python -m core.migrate` (forward-only SQL files in `migrations/`, applied once each).
- Create an admin (never possible through the web API): `python -m auth.cli create-admin you@company.com`.
  Needs `TOKEN_ENCRYPTION_KEY`; it asks for a password and an authenticator code before creating anything.
- Roles `creator`, `brand`, `admin` are checked on the server by `auth.deps.require_role`. Sessions are server-side, in an
  HttpOnly cookie; unsafe requests need the `X-CSRF-Token` header returned by login and `/api/v1/auth/me`.
- Admins must complete two-step verification each session. Admin actions are written to an append-only audit log.
- Sign-up stays closed (503) until an email provider exists (`EMAIL_BACKEND`), so no unverifiable accounts are created.
- Tests: `TEST_DATABASE_URL=postgresql://... python -m pytest` (account tests skip without it).

## Free email (no SMTP, no domain)

Render's free plan blocks outbound SMTP, so mail goes through a small Google Apps Script that runs in a Gmail account
and sends from it. The app calls it over HTTPS (`EMAIL_BACKEND=webhook`). Script: `tools/mail_relay.gs`.
1. script.google.com > New project > paste `tools/mail_relay.gs`.
2. Project Settings > Script properties > add `MAIL_SECRET` = 16+ random characters (same value you put in Render).
3. Deploy > New deployment > type Web app > Execute as: Me, Who has access: Anyone > Deploy; approve Google's permission prompt.
4. In Render set `EMAIL_BACKEND=webhook`, `MAIL_WEBHOOK_URL` (the web app URL ending /exec), `MAIL_WEBHOOK_SECRET`.
Gmail's daily sending quota applies. Anyone with the URL AND the secret could send mail as that account: keep both private.
