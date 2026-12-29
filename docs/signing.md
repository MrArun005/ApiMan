# Signing the desktop app

The *Desktop app* workflow signs the builds **when the repository has the certificates**. Without them it builds
exactly as before: unsigned, so macOS asks for right-click → Open and Windows shows "More info → Run anyway".
Nothing else needs changing: add the secrets below (GitHub → the repository → Settings → Secrets and variables →
Actions) and the next push to `main` or version tag is signed. Pull requests are never signed.

## macOS: Developer ID and notarisation

Needs an Apple Developer Program membership (paid, yearly).

| Secret | What it is |
|---|---|
| `MACOS_CERTIFICATE` | your **Developer ID Application** certificate with its private key, exported from Keychain Access as a `.p12`, then base64: `base64 -i DeveloperID.p12 \| pbcopy` |
| `MACOS_CERTIFICATE_PWD` | the password you gave the `.p12` when exporting |
| `APPLE_ID` | the Apple ID (email) of the developer account |
| `APPLE_TEAM_ID` | the 10-character Team ID (developer.apple.com → Membership) |
| `APPLE_APP_PASSWORD` | an **app-specific password** made at account.apple.com → Sign-In and Security (not the account's own password) |

What the workflow then does: imports the certificate into a keychain that exists only for that run; PyInstaller signs
every binary in `ApiMan.app` with the hardened runtime and a timestamp (`tools/build_desktop.py`,
`tools/entitlements.plist`); the signature is verified; the built-app check runs against the signed app; Apple
notarises it (`notarytool`) and the ticket is stapled, so it opens without a warning even offline.

With only the two certificate secrets the app is signed but not notarised: macOS still warns. Add all five.

## Windows: Authenticode

| Secret | What it is |
|---|---|
| `WINDOWS_CERTIFICATE` | a code-signing certificate with its private key as a `.pfx`, base64: `[Convert]::ToBase64String([IO.File]::ReadAllBytes("cert.pfx"))` |
| `WINDOWS_CERTIFICATE_PWD` | the `.pfx` password |

`ApiMan.exe` is signed with SHA-256 and a timestamp, then verified. Two things to know: certificate authorities
now issue most code-signing certificates on a hardware token or a cloud HSM, which can't be exported as a `.pfx`
(that needs the provider's own signing step in place of this one); and SmartScreen keeps warning for a new
certificate until enough people have run the app. That includes EV certificates: Microsoft removed their instant
pass in 2024. The free route for this project is the SignPath Foundation: see
[CODE_SIGNING_POLICY.md](../CODE_SIGNING_POLICY.md).

## Checked, and not

The steps are skipped when the secrets are absent, and that path runs on every build. The signing path itself has
**not run yet**: it needs real certificates. Expect to watch the first signed run; the workflow fails loudly (not
silently unsigned) if the identity is missing, the hardened runtime is off, or Apple rejects the app.

In-app updates are unaffected: the updater replaces the whole app with the release's, which is signed the same way.
