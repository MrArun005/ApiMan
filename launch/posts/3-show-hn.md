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
