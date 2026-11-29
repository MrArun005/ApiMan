"""Starting a Robot Framework run and following it to its end: the secrets file, the command line, the console
tee and the final meta.json."""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from . import runs
from .config import HERE
from .robot_projects import robot_inside, robot_project_dir, robot_python
from .runs import RunBusy, prune_runs, robot_events, robot_summary, run_calls, run_going, runs_dir, write_meta


def robot_at_least(version, want):
    try:
        return tuple(int(x) for x in str(version).split(".")[:2]) >= want
    except ValueError:
        return False


def robot_start(root, stores, body):
    if not isinstance(body, dict):
        raise ValueError("Invalid request body")
    pid = str(body.get("project") or "")
    project = robot_project_dir(root, pid)
    target = robot_inside(project, str(body.get("suite") or "."))
    if not target.exists():
        raise FileNotFoundError(str(body.get("suite")))
    project_varfile = None
    if body.get("varfile"):  # the project's own variable file (env/qa.yaml)
        project_varfile = robot_inside(project, str(body["varfile"]))
        if not project_varfile.is_file():
            raise FileNotFoundError(str(body["varfile"]))
    py = robot_python(project, root)
    if "error" in py:
        raise ValueError(py["error"])
    variables, env_name = {}, ""
    if body.get("envId"):
        env = stores["environments"].get(str(body["envId"]))
        env_name = env.get("name", "")
        variables.update({v["key"]: v.get("value", "") for v in env.get("values", [])
                          if isinstance(v, dict) and v.get("key") and v.get("enabled", True) is not False})
    data = body.get("data")
    if data not in (None, ""):
        if not isinstance(data, dict):
            raise ValueError("Test data must be a JSON object: each key becomes a ${variable}.")
        variables.update(data)
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
    prune_runs(root)
    out = runs_dir(root, create=True) / run_id
    out.mkdir(parents=True)
    (out / "shots").mkdir()
    # Secrets go through a file only this user can read (never the command line), deleted when the run ends.
    # A Python variable file (get_variables) works on every Robot version; JSON ones need Robot 6.1+.
    values = json.dumps({k: v for k, v in variables.items() if isinstance(k, str) and k.strip()})
    fd, varfile = tempfile.mkstemp(suffix=".py", prefix="apiman_vars_")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"import json\n\n\ndef get_variables():\n    return json.loads({values!r})\n")
    cmd = [py["path"], "-m", "robot", "--listener", f"{HERE / 'robot_listener.py'};{out}",
           "--variablefile", varfile, "--outputdir", str(out), "--consolecolors", "off", "--consolewidth", "100"]
    if project_varfile:  # after ApiMan's, so test data still wins (the first variable file wins)
        cmd += ["--variablefile", str(project_varfile)]
        env_name = project_varfile.relative_to(project).as_posix()
    if body.get("test"):
        # one argv entry with "=": a name starting with "-" stays a name; * ? [ are escaped so it's not a pattern
        cmd.append("--test=" + re.sub(r"([*?\[])", r"[\1]", str(body["test"])))
    for tag in [t.strip() for t in str(body.get("include") or "").split(",") if t.strip()]:
        cmd.append(f"--include={tag}")
    shown = target.relative_to(project).as_posix()  # what you picked, even when the whole project is parsed for its setups
    inits = [d for d in target.parents if d == project or project in d.parents]
    if target != project and any((d / "__init__.robot").is_file() for d in inits) and robot_at_least(py["version"], (6, 1)):
        cmd += ["--parse-include", str(target)]  # the whole project is the suite, so its __init__ setups run too
        target = project
    cmd.append(str(target))
    meta = {"id": run_id, "project": pid, "projectName": project.name, "target": shown,
            "test": body.get("test") or "", "include": body.get("include") or "", "env": env_name,
            "speed": "full" if body.get("speed") == "full" else "watch",
            "started": time.time(), "status": "running", "robot": py["version"], **runs.run_context(root, body)}
    with runs.RUNS_LOCK:
        if run_going():
            os.unlink(varfile)
            shutil.rmtree(out, ignore_errors=True)
            raise RunBusy("Another run is going: wait for it or stop it first.")
        runs.RUNS[run_id] = None  # before meta.json says running, so a poll never takes it for an interrupted run
    write_meta(out, meta)
    log = open(out / "console.txt", "wb")
    try:
        watch = body.get("speed", "watch") == "watch"  # Watch: each browser step stays on screen a moment
        proc = subprocess.Popen(cmd, cwd=project, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                # PYTHONDONTWRITEBYTECODE: importing the secrets file must not leave a .pyc copy in __pycache__
                                env={**os.environ, "APIMAN_STEP_DELAY": "0.6" if watch else "0", "PYTHONDONTWRITEBYTECODE": "1",
                                     "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},  # one encoding for the console on every OS
                                **({"start_new_session": True} if os.name != "nt" else {}))
    except OSError as e:
        log.close()
        os.unlink(varfile)
        meta.update(status="failed", ended=time.time(), error=str(e))
        write_meta(out, meta)
        with runs.RUNS_LOCK:
            runs.RUNS.pop(run_id, None)
        raise
    print(f"\n[automation] {project.name}: running {meta['target']} with {py['path']} (Robot Framework {py['version']})", flush=True)
    tee = threading.Thread(target=robot_tee, args=(proc, log, meta), daemon=True)
    tee.start()
    with runs.RUNS_LOCK:
        runs.RUNS[run_id] = proc
        runs.VARFILES[run_id] = varfile
    threading.Thread(target=robot_finish, args=(out, proc, tee, varfile, meta), daemon=True).start()
    return meta


def robot_tee(proc, log, meta):
    """Robot's console output goes to the run's console.txt and to the terminal ApiMan runs in."""
    for line in iter(proc.stdout.readline, b""):
        log.write(line)
        log.flush()
        try:
            sys.stdout.write(line.decode("utf-8", "replace"))
            sys.stdout.flush()
        except (OSError, ValueError, AttributeError):
            pass  # no terminal (desktop app): the file still has it
    log.close()


def robot_finish(out, proc, tee, varfile, meta):
    code = proc.wait()
    tee.join(10)  # console.txt complete before the run is reported done
    try:
        os.unlink(varfile)
    except OSError:
        pass
    with runs.RUNS_LOCK:
        stopped = meta["id"] in runs.STOPPING
    s = robot_summary(robot_events(out))
    # Robot exits 0 only when every test passed: 1-250 failures, 251+ errors, negative when killed
    meta.update(s, ended=time.time(), exitCode=code, status="stopped" if stopped else "passed" if code == 0 else "failed")
    meta["calls"] = run_calls(robot_events(out))
    write_meta(out, meta)
    with runs.RUNS_LOCK:  # only now: until the final meta.json is written, the run is still this server's
        runs.RUNS.pop(meta["id"], None)
        runs.VARFILES.pop(meta["id"], None)
        runs.STOPPING.discard(meta["id"])
    print(f"[automation] {meta['projectName']}: {meta['status']}, {s['passed']} passed, {s['failed']} failed, "
          f"{s['http']} API calls. Report: {out / 'report.html'}", flush=True)
