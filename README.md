# Opener Desk (free, runs on Gemini)

Upload screenshots of a Hinge profile and get opener drafts written in your voice.
You review, edit and send each message yourself in the Hinge app. This project never
connects to, scrapes or automates Hinge.

Cost: GitHub free + Render free + Gemini free tier = Rs 0 (see "Good to know").

## A. Get your free Gemini key (2 minutes)
1. Open https://aistudio.google.com/apikey and sign in with Google.
2. Click "Create API key" and copy it. Keep it private.

## B. Upload to GitHub (no commands needed)
1. On github.com click + > New repository. Name it `opener-desk`. Create it.
2. Click "uploading an existing file".
3. Open the unzipped folder, select EVERYTHING inside it (app.py, static, render.yaml ...)
   and drag it into the GitHub page. Wait for the upload to finish.
4. Click "Commit changes".
Check that `render.yaml` and `app.py` appear at the top level of the repo (not inside another folder).

## C. Deploy on Render (free)
1. Sign up at https://render.com using "Sign in with GitHub".
2. New + > Blueprint > pick your `opener-desk` repo > Apply.
3. When asked for GEMINI_API_KEY, paste your key. (APP_TOKEN is created automatically.)
4. Wait for the deploy to finish, then open the `.onrender.com` link at the top.
5. Get your password: Render > opener-desk > Environment > APP_TOKEN > copy it.
6. On the page, go to "My voice", fill it in, then add a profile and press "Write my comments".
   The first time, it asks for the token. Paste it.
7. Phone: open the link > Share/Menu > Add to Home Screen.

To update later: edit a file on GitHub (or upload again). Render redeploys by itself.

## Run on your own computer instead (optional)
Install Python 3.10+. Windows: double-click run_windows.bat. Mac/Linux: ./run_mac_linux.sh.
First run creates `.env` for you: paste your key after GEMINI_API_KEY=, save, run again.

## Good to know
- Gemini free-tier content may be used by Google to improve its products. Screenshots show other
  people's photos and details; pasting profile text instead sends less.
- Free-tier limits are low and can change. "Limit reached" = wait a minute, or try later.
- Render free sleeps after ~15 minutes idle; the first request after that takes 30-60 seconds.
- "My voice" and History are saved per browser (use Back up to keep a copy).
- "Model not found": in Render > Environment add GEMINI_MODEL with a current Flash model name from AI Studio.
- Never put your real key in a file on GitHub. Only paste it into Render's Environment settings.
