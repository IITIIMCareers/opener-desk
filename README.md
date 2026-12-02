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

## Go live with real Instagram data (recommended: Instagram Login, no Facebook Page)

Creators sign in with Instagram itself, so they don't need a Facebook Page. They still need a **Business or
Creator** account (free to switch). Personal accounts can't be read by any app.

1. In your Meta app add the product *Instagram* and open *API setup with Instagram login*.
2. Add `BASE_URL/auth/instagram/callback` under *Business login settings > OAuth redirect URIs* (exact match).
3. Request the permissions `instagram_business_basic` and `instagram_business_manage_insights`.
4. Copy the **Instagram app ID** and **Instagram app secret** (shown on that page, different from the Facebook
   App ID) into `IG_LOGIN_APP_ID` and `IG_LOGIN_APP_SECRET`, then redeploy.
5. Add each tester under *App roles > Instagram testers* and have them accept the invite in Instagram
   (Settings > Apps and websites > Tester invites). **Before the public can connect you need App Review**
   (advanced access to both permissions, privacy policy at `/privacy`, data deletion, business verification).

When those two variables are set, the Facebook route below is not used.

## Alternative: Facebook Login for Business (needs a linked Page)

This uses Meta's official Instagram Graph API through Facebook Login for Business ("Unified login", the
only option for newer Meta apps). It does not scrape.

1. Create an app at developers.facebook.com with the use case *Manage messaging & content on Instagram*,
   and connect a business portfolio (required for Unified login).
2. Open *Use cases > Customize > API setup with Unified login*. Create a login configuration
   (token type: **User access token**; permissions `instagram_basic`, `instagram_manage_insights`,
   `pages_show_list`, `pages_read_engagement`). Copy its **Configuration ID**.
3. Register the redirect URI `BASE_URL/auth/instagram/callback` (https, exact match) on the same page.
4. In *App settings > Basic* copy the **App ID** and **App secret**. Set `FB_APP_ID`, `FB_APP_SECRET`,
   `FB_CONFIG_ID` (and `BASE_URL`, `DEMO_MODE=0`).
5. Add your own Facebook account under *App roles > Roles*, run the flow once. Your Instagram account must
   be Creator/Business **and linked to a Facebook Page**.
6. **Before real creators can connect you need App Review** (advanced access to the permissions above, a
   privacy policy at `/privacy`, data deletion at `/privacy#delete`, and business verification).
   Until then only people with a role on the app can sign in.

Creators need a **Creator or Business** account. Personal accounts can't be read. Switching is free in
Instagram settings, and the type-in-your-numbers option is the fallback.

> The live path is tested against a mocked Instagram that follows Meta's documented response shapes
> (token exchange, profile, media, per-post insights, a failing metric set). It has not been run
> against the real API, so the first test with your own account is the real check.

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

- Instagram access tokens are used once during sign-in and are never stored or logged. Re-syncing a
  creator means asking them to connect again. Add encrypted token storage and refresh only when you want
  automatic monthly updates.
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
