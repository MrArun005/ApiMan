# Code signing policy

**Status: ApiMan's Windows releases are not signed yet.** The project applied to the
SignPath Foundation in December 2026. This policy describes how releases will be signed if it is accepted. From then on:

> Free code signing provided by [SignPath.io](https://about.signpath.io/), certificate by [SignPath Foundation](https://signpath.org/)

## What is signed

- Only `ApiMan.exe`, built from this repository. Files made by other projects are not signed as ApiMan's.
- Only releases: builds of a version tag (`v1.2.3`), made by the
  [Desktop app workflow](.github/workflows/desktop.yml) on GitHub's own runners. Builds from pull requests, branches
  or someone's own computer are never signed.
- Every signing request is approved by hand, for that one release.

The SignPath certificate covers Windows only. The macOS app is separate: see [docs/signing.md](docs/signing.md).

## Team roles

| Role | Who | What they do |
|---|---|---|
| Author | [Arun Mallikarjun](https://github.com/MrArun005) | may change the source code |
| Reviewer | [Arun Mallikarjun](https://github.com/MrArun005) | reviews every change proposed by anyone else before it is merged |
| Approver | [Arun Mallikarjun](https://github.com/MrArun005) | approves each signing request |

Everyone with one of these roles must use multi-factor authentication on GitHub and on SignPath.

## Privacy

ApiMan has no account, no telemetry and no server of its own. It does not send information about you or your computer
to the project.

It connects to other systems in these cases:

- **Update check, automatic.** The desktop app asks GitHub (`api.github.com`) for the latest release every few hours.
  The request holds no user, computer or version details; as with any web request, GitHub sees your IP address. An
  update is downloaded from GitHub.
- **Requests you send or run,** including collection runs and OAuth sign-ins, go to the servers those requests name,
  or through the proxy you set.
- **Git, GitHub and GitLab,** when you use those features: the servers of your repositories.
- **AI features, off until you set up a provider.** What a feature needs is then sent to the provider you chose.
  Saved secrets are masked first unless you turn that off.
- **AI apps you connect to ApiMan (MCP)** read collections and results from ApiMan with secrets masked. What such an
  app does with them is up to that app.
- **Robot Framework projects** are your own code and connect to whatever they are written to use.

Those services have their own privacy policies: for example
[GitHub's](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement).

## Removing ApiMan

ApiMan has no installer. On Windows, quit it and delete the `ApiMan` folder you unzipped. On macOS, move
`ApiMan.app` to the Bin. If you connected AI apps, use **Remove** in ApiMan first.

Your own data stays until you delete it: the data folder (`ApiMan` in your home folder unless you chose another), the
`.apiman-*.json` settings files in your home folder, and downloaded updates (`%LOCALAPPDATA%\ApiMan\updates` on
Windows, `~/Library/Application Support/ApiMan/updates` on macOS). AI provider keys are in your system's credential
store under "ApiMan AI".

## Reporting a problem

If a signed file looks wrong, or you think the signature was misused, open an
[issue](https://github.com/MrArun005/ApiMan/issues).
