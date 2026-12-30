# Contributing to ApiMan

Thanks for helping! Bug reports, ideas and pull requests are all welcome.

## Report a bug or ask for a feature

Open an [issue](https://github.com/MrArun005/ApiMan/issues/new/choose) and pick a template. For a bug, the version
(the release you downloaded), your system, and the steps that show it are what help most. Please leave tokens and private URLs
out of anything you paste.

## Run it from source

You only need Python 3:

```bash
git clone https://github.com/MrArun005/ApiMan.git && cd ApiMan
python3 server.py
```

There's no build step: the app is `index.html`, ES modules in `js/` and `app.css`, served by `server.py` (the
`backend/` package, Python standard library only).

## Make a change

1. Read [DESIGN.md](DESIGN.md) before touching the UI: every control comes from the design system (`js/ui.js`).
2. Keep the safety guarantees in [README → Safety](README.md#safety).
3. Run the checks before opening a pull request:

```bash
node tools/ui-lint.mjs
node tools/module-check.mjs
node --test tests/js/*.mjs
python3 test_server.py
```

With ApiMan running (`python3 server.py --port 5599 --no-browser --data "$(mktemp -d)"`), also run
`APP=http://127.0.0.1:5599/ node tools/layout-check.mjs` and `node tools/consistency-check.mjs` (they need Playwright).

4. Open a pull request that says what changes and why. Small, focused pull requests are reviewed fastest.

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE).
