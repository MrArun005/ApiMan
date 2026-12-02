# ApiMan launch kit

Post these yourself, in this order, a few days apart. Reply to every comment the same day: early replies matter more than the post.
Attach `apiman-demo.mp4` (or the GIF) wherever the site allows video. Push the `v1.7.0` tag first so the download link works.

---

## 1. Robot Framework forum (forum.robotframework.org, "Show and tell") and the Robot Framework Slack

**Title:** I built an API client that runs Robot Framework suites, with the browser live beside the steps

Hi all,

I test APIs with Robot Framework at work and kept jumping between Postman for poking at requests and a terminal for `robot`. So I built ApiMan, a small desktop API client where both live in one place:

- Open a Robot project and run it: every test and keyword appears as it runs, with each HTTP call and its status, and a Browser-library test shows its browser live next to the steps.
- Pair a Postman-style collection with a Robot project and run the collection with the project's own test data as one suite.
- Requests, environments and collections are plain Postman v2.1 files in a folder of yours, so they sit in git next to your `.robot` files.
- No account, runs locally, the app is about 25 MB, and it runs from source with just Python's standard library.

30-second demo: (attach the video)

Download (macOS and Windows): https://github.com/MrArun005/ApiMan/releases/latest
Source: https://github.com/MrArun005/ApiMan

It is early and I would really like to hear what breaks or what is missing for how you run Robot. Issues or replies here both work.

---

## 2. Reddit: r/QualityAssurance and r/softwaretesting (one post each, a few days apart)

**Title:** Free, local API client that also runs Robot Framework, with no account. Looking for testers.

I built ApiMan because I wanted Postman's request workflow without the account or the cloud workspace, plus my Robot Framework runs in the same window.

What it does today:
- Postman-style requests, environments, scripts (`pm.test`, `pm.expect`, `pm.environment`) and a collection runner with no monthly limit
- Right-click any value in a JSON response to make a test from it, or to save it as a variable for the next request, with no code
- Compare a response with the same request sent to another environment (staging vs prod) in one click
- Mock servers from your saved examples, on your own machine
- Robot Framework projects: run them live, with each step, each API call, and the browser for UI tests
- Everything is plain Postman v2.1 files in your own folder, so git works

What it does not do (yet): team sharing in the cloud, gRPC, npm packages inside scripts.

Download: https://github.com/MrArun005/ApiMan/releases/latest
I would love blunt feedback: what would stop you from using it at work?

---

## 3. Show HN (after the first two have shaken out the obvious bugs)

**Title:** Show HN: ApiMan – a local API client that keeps Postman files in your git repo

**Text:**
ApiMan is a desktop API client I built because I wanted Postman's workflow without an account, a cloud workspace or Electron.

- Collections and environments are plain Postman v2.1 files in a folder you choose, so they live in git and you can move back to Postman any time.
- The app is a native web view (about 25 MB). It also runs from source with nothing but Python's standard library.
- Scripts run Postman's `pm.*` API in a sandboxed worker with no network of its own; `pm.sendRequest` goes through the app and a script can't quietly change which server your token goes to.
- It has a few things I haven't seen elsewhere: diff a response against the same request in another environment, right-click a JSON value to make a test or a variable, local mock servers from saved examples, and Robot Framework runs with a live browser view.
- AI apps (Claude, Cursor and others) can drive it over MCP, and secrets reach them masked.

Missing today: cloud team sharing, gRPC, npm packages in scripts.

https://github.com/MrArun005/ApiMan

---

## 4. Listings (one-time, 10 minutes each)

- **alternativeto.net**: add ApiMan as an alternative to Postman, Insomnia and Bruno. Tags: API client, REST, open source, offline, Robot Framework.
- **"awesome" lists**: open a pull request adding one line to an awesome list of API tools and to an awesome Robot Framework list:
  `- [ApiMan](https://github.com/MrArun005/ApiMan) - Local, account-free API client on plain Postman files, with Robot Framework runs.`

---

## 5. The top of the README (first screen sells it)

Put the demo GIF right under the title, then three lines:

> **ApiMan** is a local API client that keeps your requests as Postman files in your own folder, and runs your Robot Framework tests in the same window.
> No account, no cloud workspace, about 25 MB.
> **[Download for macOS or Windows](https://github.com/MrArun005/ApiMan/releases/latest)**

---

## What to watch in the first two weeks

- GitHub stars and release downloads (Insights → Traffic shows where visitors came from).
- Every issue and comment: the first ten people who report something are your first users. Answer them fast.
- The one question to ask everyone who tries it: "What would stop you from using this at work?"
