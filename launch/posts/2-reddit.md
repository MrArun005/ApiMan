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
