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
