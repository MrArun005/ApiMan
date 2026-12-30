"""The ApiMan local server, as a package: server.py (python3 server.py [run ...]) is its entry point.

Imports go one way, from the HTTP layer down to the pieces it uses, never back up:

    main -> headless_run -> http_handler -> {proxy, collection_runs, robot_runner, apps, instance, monitors, convert, hosting -> gitrepo,
                                             mcp.http -> mcp.protocol -> mcp.registry -> mcp.context}
         -> robot_projects -> runs -> stores -> postman_v3 -> (stdlib only)   (config, masking, browser: leaves;
            gitrepo -> runs, masking, postman_v3; monitors -> gitrepo; hosting -> config; convert -> runs, stores)

demo (the made-up shop on its own local port, and the sample collection, environment and Robot project that call it)
uses stores only; main and http_handler start it.

monitors (CI workflow files that run a collection on a schedule, and their runs read from GitHub / GitLab) uses
gitrepo, stores, masking and config, and keeps no state: the workflow files in the repository are the record.
postman_v3 translates a Postman v3 collection folder (one YAML file per request) to and from the v2.1 dict the rest
of the app uses; stores serves those folders (and *.environment.yaml files) next to JSON, and convert moves a document
between the two layouts.

mcp (the MCP server for AI apps: backend/mcp/__init__.py lists its modules, docs/mcp.md explains them) sits beside
http_handler: its transports (stdio, HTTP at /mcp) call the same stores, proxy, runs and robot modules, and nothing in
it imports http_handler. main starts it for `mcp` and `mcp-install`.

ai (AI providers: backend/ai/__init__.py lists its modules, docs/ai.md explains them) is called by http_handler for
/api/ai/…: ai.routes -> ai.chat -> ai.providers -> ai.outbound -> {netconfig, config, masking}. Its keys are owned by the
operating system's credential store, never by a module or a file.

Each piece of mutable state has one owner module and is used as module.NAME, never copied by a from-import:
config.SERVER_PORT / CA_FILE, http_handler.Handler.stores / RUN_JOB / RUN_EVENTS, runs.RUNS / STOPPING / VARFILES /
COLLECTION_RUNS / RUNS_LOCK, instance.INSTANCE_FILE, gitrepo.LOCK / OP / JOB, hosting.FLOWS / SETTINGS_FILE,
mcp.http.TOKEN_FILE / SESSIONS, demo.SERVER / TOKENS / ORDERS, mcp.registry.REGISTRY, ai.settings.SETTINGS_FILE, ai.keys.STORE, ai.chat.CHATS.
Tokens for GitHub/GitLab are owned by git's credential helper, never by a module. In the data folder, <data>/.apiman
holds stores' secrets.json (secret values of v3 documents) and v3-ids.json (item ids v3 files don't carry), each
written only by stores.PrivateMap.
"""
