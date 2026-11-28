"""The ApiMan local server, as a package: server.py (python3 server.py [run ...]) is its entry point.

Imports go one way, from the HTTP layer down to the pieces it uses, never back up:

    main -> headless_run -> http_handler -> {proxy, collection_runs, robot_runner, apps, instance, hosting -> gitrepo}
         -> robot_projects -> runs -> stores -> config   (masking, browser: leaves; gitrepo -> runs, masking;
                                                          hosting -> config)

Each piece of mutable state has one owner module and is used as module.NAME, never copied by a from-import:
config.SERVER_PORT / CA_FILE, http_handler.Handler.stores / RUN_JOB / RUN_EVENTS, runs.RUNS / STOPPING / VARFILES /
COLLECTION_RUNS / RUNS_LOCK, instance.INSTANCE_FILE, gitrepo.LOCK / OP / JOB, hosting.FLOWS / SETTINGS_FILE.
Tokens for GitHub/GitLab are owned by git's credential helper, never by a module.
"""
