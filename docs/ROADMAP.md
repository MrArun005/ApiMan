# ApiMan roadmap

What's planned next. Want something sooner, or something that isn't here? Open an
[issue](https://github.com/MrArun005/ApiMan/issues/new/choose): requests from people using ApiMan decide the order.

## Coming next

- **One-click Robot Framework setup**: install Robot Framework and its libraries from inside the app, no terminal.
- **gRPC requests**, alongside REST, GraphQL, WebSocket and Server-Sent Events.
- **npm libraries in scripts** (`require`), for collections that use them in Postman.
- **More OAuth 2.0 grants**: implicit and device code, next to authorization code, client credentials and password.
- **Signed Windows releases** (see the [code signing policy](../CODE_SIGNING_POLICY.md)).
- **Import from Insomnia and Bruno**, next to Postman, OpenAPI and cURL.

## By design

- **Sharing with a team goes through git** (GitHub, GitLab or any remote) rather than a cloud workspace: your
  collections stay plain files you own, with history and reviews. ApiMan's Changes screen and GitHub/GitLab sign-in
  make that a couple of clicks.
- **Custom WebSocket handshake headers**: the browser engine ApiMan's window uses doesn't allow setting them; tokens
  can go in the URL or the first message.
