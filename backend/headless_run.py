"""`server.py run`: headless collection runs for CI.

Scripts in collections may be untrusted, and only a browser sandbox isolates them safely, so the run happens in a
headless Chrome / Chromium / Edge already on the machine, driving the same runner as the app. Nothing to install.
This module reads iteration data, drives the page through http_handler.RUN_JOB / RUN_EVENTS and writes the
JUnit, JSON and HTML reports."""
import argparse
import csv
import io
import json
import os
import queue
import re
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import config, http_handler
from .browser import find_browser
from .config import DEFAULT_DATA
from .http_handler import AppServer, Handler
from . import postman_v3
from .stores import GLOBALS_YAML_RE, make_stores, strip_private

MAX_ITERATION_FILE = 20 * 1024 * 1024  # `run -d`: iteration data file
MAX_DATA_ROWS = 100_000


def load_json_file(path, what):
    try:
        return json.loads(Path(path).expanduser().read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise SystemExit(f"error: {what} file not found: {path}")
    except json.JSONDecodeError as e:
        raise SystemExit(f"error: {what} file isn't valid JSON ({path}): {e}")


class DataFileError(ValueError):
    """An iteration data file `server.py run -d` can't use; the message says why, for the person running it."""


def _data_value(v):
    """Iteration data values become strings, as in Postman: 3 -> "3", true -> "true", null -> ""."""
    if isinstance(v, str):
        return v
    if v is None:
        return ""
    return json.dumps(v, ensure_ascii=False)  # numbers and booleans as JSON writes them


def parse_iteration_data(text, fmt):
    """Rows for a data-driven run: a list of {column: string}, one per iteration.
    fmt "csv": a header row, then one row per iteration (RFC 4180 quoting); fmt "json": an array of flat objects."""
    if not text.strip():
        raise DataFileError("the file is empty")
    rows = []
    if fmt == "json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise DataFileError(f"it isn't valid JSON: {e}")
        if not isinstance(data, list):
            raise DataFileError('a JSON data file must be an array of objects, e.g. [{"id": 1}, {"id": 2}]')
        if len(data) > MAX_DATA_ROWS:
            raise DataFileError(f"it has {len(data)} rows; the limit is {MAX_DATA_ROWS}")
        for n, obj in enumerate(data, 1):
            if not isinstance(obj, dict):
                raise DataFileError(f"row {n} isn't an object (each array item must be a flat object of column: value)")
            for k, v in obj.items():
                if isinstance(v, (dict, list)):
                    raise DataFileError(f'row {n}, "{k}": nested objects and arrays aren\'t supported, only flat objects of text, numbers and true/false')
            rows.append({k: _data_value(v) for k, v in obj.items()})
    else:
        old = csv.field_size_limit()
        csv.field_size_limit(MAX_ITERATION_FILE)  # one big quoted cell is fine as long as the file is within the limit
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        header = None
        try:
            for rec in reader:
                if not rec:
                    continue  # blank lines (e.g. a trailing newline) aren't rows
                if header is None:
                    header = [c.strip() for c in rec]
                    for i, c in enumerate(header, 1):
                        if not c:
                            raise DataFileError(f"column {i} of the header row has no name")
                    dup = next((c for i, c in enumerate(header) if c in header[:i]), None)
                    if dup is not None:
                        raise DataFileError(f'the header row names the column "{dup}" twice')
                    continue
                if len(rec) != len(header):
                    raise DataFileError(f"row {len(rows) + 1} (line {reader.line_num}) has {len(rec)} value{'s' * (len(rec) != 1)}, "
                                        f"but the header row has {len(header)} column{'s' * (len(header) != 1)}")
                if len(rows) >= MAX_DATA_ROWS:
                    raise DataFileError(f"it has more than {MAX_DATA_ROWS} rows; the limit is {MAX_DATA_ROWS}")
                rows.append(dict(zip(header, rec)))
        except csv.Error as e:
            raise DataFileError(f"line {reader.line_num} isn't valid CSV: {e}")
        finally:
            csv.field_size_limit(old)
    if not rows:
        raise DataFileError("it has no data rows" + (" (only a header row)" if fmt != "json" else ""))
    return rows


def load_iteration_data(path):
    """Read and parse `-d FILE`: .json is JSON, .csv is CSV, anything else is JSON if it starts with "[", else CSV.
    Exits with a clear message when the file can't be used."""
    p = Path(path).expanduser()
    try:
        if not p.is_file():
            raise FileNotFoundError
        size = p.stat().st_size
        if size > MAX_ITERATION_FILE:
            raise SystemExit(f"error: iteration data file is too large ({size / 1048576:.1f} MB; the limit is {MAX_ITERATION_FILE // 1048576} MB): {path}")
        text = p.read_bytes().decode("utf-8-sig")  # a byte-order mark (Excel's "CSV UTF-8") is dropped
    except FileNotFoundError:
        raise SystemExit(f"error: iteration data file not found: {path}")
    except UnicodeDecodeError:
        raise SystemExit(f'error: iteration data file isn\'t UTF-8 text ({path}). Save it as "CSV UTF-8" or as JSON.')
    except OSError as e:
        raise SystemExit(f"error: can't read iteration data file {path}: {e.strerror or e}")
    ext = p.suffix.lower()
    fmt = "json" if ext == ".json" else "csv" if ext == ".csv" else "json" if text.lstrip().startswith("[") else "csv"
    try:
        return parse_iteration_data(text, fmt)
    except DataFileError as e:
        raise SystemExit(f"error: can't use iteration data file {path}: {e}")


def run_iterations(requested, rows):
    """How many iterations to run: one per data row when there is data (an explicit -n caps it), else -n (default 1)."""
    if rows:
        return len(rows) if requested is None else max(1, min(requested, len(rows)))
    return max(1, requested or 1)


def build_run_job(args, has_env, rows):
    """What the headless page runs (served as `run` in /api/info): the seam between server.py and app.js."""
    iterations = run_iterations(args.iterations, rows)
    return {"cid": "collection.json", "envId": "env.json" if has_env else "", "folder": args.folder,
            "iterations": iterations, "delay": max(0, args.delay), "bail": args.bail,
            "iterationData": rows[:iterations] if rows else None,
            "dataFile": Path(args.iteration_data).name if rows else None,  # shown in the HTML report
            "report": {"html": bool(args.html), "bodies": bool(args.html and args.report_bodies)}}


def iteration_label(r, iterations, with_data):
    """ "iteration 2 · data row 2" for console lines and reports; "" for a single iteration without data."""
    parts = []
    if iterations > 1 or with_data:
        parts.append(f"iteration {r.get('iteration', 1)}")
    if r.get("dataRow") is not None:
        parts.append(f"data row {r['dataRow']}")
    return ", ".join(parts)


def consume_run_events(events, check, show=lambda r: None):
    """Collect what the headless page posts until it's done: (results, outcome, report_html).
    check() returns an error message when the run should be given up (browser gone, timeout), else None.
    report_html is None when no report came, "" when it was over MAX_REPORT (never written)."""
    results, outcome, report = [], None, None
    while outcome is None:
        try:
            ev = events.get(timeout=0.5)
        except queue.Empty:
            err = check()
            if err:
                outcome = {"type": "fatal", "error": err}
            continue
        kind = ev.get("type")
        if kind == "result" and isinstance(ev.get("result"), dict):
            r = ev["result"]
            r.setdefault("iteration", 1)
            r.setdefault("dataRow", None)
            results.append(r)
            show(r)
        elif kind == "report" and isinstance(ev.get("html"), str):
            report = ev["html"] if len(ev["html"].encode("utf-8")) <= config.MAX_REPORT else ""
        elif kind in ("done", "fatal"):
            outcome = {"type": kind, **({"error": str(ev.get("error") or "unknown error")} if kind == "fatal" else {})}
    return results, outcome, report


def write_html_report(report, path):
    """Write the page's HTML report to --html. Returns a warning to print, or None when it was written."""
    if report is None:
        return f"no HTML report was produced, so {path} wasn't written."
    if report == "":
        return f"the HTML report was larger than {config.MAX_REPORT // 1048576} MB, so {path} wasn't written."
    Path(path).expanduser().write_text(report, encoding="utf-8")
    return None


def junit_report(results, suite_name, path, iterations=1, with_data=False):
    import xml.etree.ElementTree as ET
    root = ET.Element("testsuites", name=suite_name)
    tot = {"tests": 0, "failures": 0, "errors": 0, "time": 0.0}
    for r in results:
        which = iteration_label(r, iterations, with_data)  # "iteration 2, data row 2": test names stay unique per row
        tag = f" [{which}]" if which else ""
        secs = (r.get("timeMs") or 0) / 1000
        suite = ET.SubElement(root, "testsuite", name=" / ".join([*r["path"], r["name"]]) + (f" ({which})" if which else ""), time=f"{secs:.3f}")
        if which:
            props = ET.SubElement(suite, "properties")
            ET.SubElement(props, "property", name="iteration", value=str(r.get("iteration", 1)))
            if r.get("dataRow") is not None:
                ET.SubElement(props, "property", name="dataRow", value=str(r["dataRow"]))
        cases = failures = errors = 0
        classname = ".".join(re.sub(r"[^\w-]+", "_", x) for x in [*r["path"], r["name"]]) or "request"
        if r["error"]:
            cases += 1; errors += 1
            tc = ET.SubElement(suite, "testcase", classname=classname, name=f"{r['method']} request{tag}", time=f"{secs:.3f}")
            ET.SubElement(tc, "error", message=r["error"][:500]).text = r["error"]
        for t in r["tests"]:
            cases += 1
            tc = ET.SubElement(suite, "testcase", classname=classname, name=f"{t['name']}{tag}", time="0")
            if t["passed"] is False:
                failures += 1
                ET.SubElement(tc, "failure", message=(t["error"] or "failed")[:500]).text = t["error"] or "failed"
            elif t["passed"] is None:
                ET.SubElement(tc, "skipped")
        if not cases and r.get("skipped"):  # skipped by a script: reported as skipped, not as a pass
            cases = 1
            tc = ET.SubElement(suite, "testcase", classname=classname, name=f"{r['method']} skipped{tag}", time="0")
            ET.SubElement(tc, "skipped", message="pm.execution.skipRequest()")
        if not cases:  # a request without tests still shows up, passing if it got a response
            cases = 1
            ET.SubElement(suite, "testcase", classname=classname, name=f"{r['method']} responded {r['status']}{tag}", time=f"{secs:.3f}")
        suite.set("tests", str(cases)); suite.set("failures", str(failures)); suite.set("errors", str(errors))
        tot["tests"] += cases; tot["failures"] += failures; tot["errors"] += errors; tot["time"] += secs
    for k, v in tot.items():
        root.set(k, f"{v:.3f}" if k == "time" else str(v))
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def resolve_run_file(ref, kind, data_dir):
    """`server.py run` takes a file path, or the id or name of a document anywhere in the data folder
    ("payments/v2/Orders.json", "Orders", "environments/team/Staging.json", "Staging")."""
    if Path(ref).expanduser().exists() or not Path(data_dir).expanduser().is_dir():
        return ref
    try:
        store = make_stores(data_dir, create=False)[kind]  # only reads: nothing is created in the data folder
        doc_id = store.find(ref)
    except (OSError, ValueError) as e:
        raise SystemExit(f"error: {e}")
    return str(store.path(doc_id)) if doc_id else ref  # not found: load_json_file reports the missing file


def load_run_doc(ref, kind, data_dir, what):
    """What `server.py run` was given, as v2.1 JSON: a JSON file, a Postman v3 collection folder or *.environment.yaml
    file (the git layout), or the id or name of either in the data folder (then secret values kept in its .apiman
    come along, as in the app)."""
    p = Path(ref).expanduser()
    if not p.exists() and Path(data_dir).expanduser().is_dir():
        try:
            store = make_stores(data_dir, create=False)[kind]  # only reads: nothing is created in the data folder
            doc_id = store.find(ref)
            if doc_id:
                return store.get(doc_id)
        except (OSError, ValueError) as e:
            raise SystemExit(f"error: {e}")
    if p.is_dir() or p.suffix.lower() in (".yaml", ".yml"):
        try:
            if p.is_dir():
                return strip_private(postman_v3.read_collection(str(p)))
            read = postman_v3.read_globals if GLOBALS_YAML_RE.fullmatch(p.name) else postman_v3.read_environment
            return strip_private(read(str(p)))
        except FileNotFoundError:
            raise SystemExit(f"error: {what} file not found: {ref}")
        except (OSError, ValueError) as e:
            raise SystemExit(f"error: {what} can't be read: {e}")
    return load_json_file(ref, what)


def run_parser():
    ap = argparse.ArgumentParser(prog="server.py run", description="Run a collection headlessly, e.g. in CI. Exits 1 when a test fails or a request can't be sent.")
    ap.add_argument("collection", help="Postman v2.1 collection JSON file or Postman v3 collection folder, or the id or name of one in the data folder")
    ap.add_argument("-e", "--env", help="environment JSON or .environment.yaml file, or the id or name of one in the data folder")
    ap.add_argument("-g", "--globals", help="globals JSON file (or id in the data folder, e.g. globals.json)")
    ap.add_argument("--data", default=str(DEFAULT_DATA), help=f"data folder searched for ids and names (default: {DEFAULT_DATA})")
    ap.add_argument("--var", action="append", default=[], metavar="KEY=VALUE", help="set an environment variable (repeatable), e.g. --var token=$API_TOKEN")
    ap.add_argument("--folder", help="run only the folder with this name")
    ap.add_argument("-n", "--iterations", type=int, help="how many times to run (default 1, or one per data row with -d; caps the rows)")
    ap.add_argument("-d", "--iteration-data", metavar="FILE", help="CSV (header row + one row per iteration) or JSON (array of flat objects); "
                    "each row's values are {{column}} variables for its iteration")
    ap.add_argument("--delay", type=int, default=0, metavar="MS", help="pause between requests")
    ap.add_argument("--bail", action="store_true", help="stop at the first failure")
    ap.add_argument("--junit", metavar="FILE", help="write a JUnit XML report (for CI test tabs)")
    ap.add_argument("--json", metavar="FILE", help="write a JSON report")
    ap.add_argument("--html", metavar="FILE", help="write a self-contained HTML report (no headers or bodies unless --report-bodies)")
    ap.add_argument("--report-bodies", action="store_true", help="include request/response headers and bodies in the HTML report (credentials masked)")
    ap.add_argument("--browser", help="path to Chrome, Chromium or Edge (default: found automatically, or $APIMAN_BROWSER)")
    ap.add_argument("--ca-file", help="PEM file with your company's root CA, for internal HTTPS APIs")
    ap.add_argument("--timeout", type=float, default=1800, metavar="SECONDS", help="give up after this long (default 1800)")
    return ap


def run_main(argv):
    args = run_parser().parse_args(argv)

    if args.ca_file:
        config.CA_FILE = str(Path(args.ca_file).expanduser().resolve())
        ssl.create_default_context().load_verify_locations(cafile=config.CA_FILE)
    if args.iterations is not None and args.iterations < 1:
        raise SystemExit("error: -n/--iterations must be 1 or more")
    if args.report_bodies and not args.html:
        print("warning: --report-bodies only applies to the HTML report (--html FILE); ignoring it.", file=sys.stderr)
    rows = load_iteration_data(args.iteration_data) if args.iteration_data else None  # before the browser: bad data fails fast
    browser = find_browser(args.browser)
    if not browser:
        raise SystemExit("error: no Chrome, Chromium or Edge found. Install one, or pass --browser /path/to/chrome (or set APIMAN_BROWSER).")

    col = load_run_doc(args.collection, "collections", args.data, "collection")
    if not (isinstance(col, dict) and isinstance(col.get("info"), dict) and isinstance(col.get("item"), list)):
        raise SystemExit("error: that file isn't a Postman v2.1 collection (export it from Postman or ApiMan as JSON).")
    env = load_run_doc(args.env, "environments", args.data, "environment") if args.env else None
    if env is not None and not (isinstance(env, dict) and isinstance(env.get("values"), list)):
        raise SystemExit("error: that file isn't a Postman environment.")
    for kv in args.var:
        if "=" not in kv:
            raise SystemExit(f"error: --var needs KEY=VALUE, got {kv!r}")
        k, v = kv.split("=", 1)
        env = env or {"name": "Command line", "values": []}
        env["values"] = [x for x in env["values"] if not (isinstance(x, dict) and x.get("key") == k)] + [{"key": k, "value": v, "enabled": True}]

    tmp = tempfile.TemporaryDirectory(prefix="apiman-run-")
    data = Path(tmp.name) / "data"
    (data / "environments").mkdir(parents=True)
    (data / "collection.json").write_text(json.dumps(col), encoding="utf-8")
    if env is not None:
        env.setdefault("name", "Environment")
        (data / "environments" / "env.json").write_text(json.dumps(env), encoding="utf-8")
    if args.globals:
        g = load_run_doc(args.globals, "environments", args.data, "globals")
        g["_postman_variable_scope"] = "globals"
        g.setdefault("name", "Globals")
        (data / "environments" / "globals.json").write_text(json.dumps(g), encoding="utf-8")

    Handler.stores = make_stores(str(data))
    http_handler.RUN_JOB = build_run_job(args, env is not None, rows)
    iterations, with_data = http_handler.RUN_JOB["iterations"], rows is not None
    http_handler.RUN_EVENTS = queue.Queue()
    srv = AppServer(("127.0.0.1", 0), Handler)
    config.SERVER_PORT = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cmd = [browser, "--headless=new", "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-sync",
           "--disable-background-networking", "--mute-audio", f"--user-data-dir={Path(tmp.name) / 'profile'}"]
    if sys.platform.startswith("linux") and hasattr(os, "geteuid") and os.geteuid() == 0:
        cmd.append("--no-sandbox")  # Chrome refuses to start as root otherwise (common in CI containers); scripts stay in ApiMan's own sandbox
    proc = subprocess.Popen([*cmd, f"http://127.0.0.1:{config.SERVER_PORT}/"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    paint = (lambda code, t: f"\033[{code}m{t}\033[0m") if color else (lambda code, t: t)
    try:
        "✓✗".encode(sys.stdout.encoding or "ascii")
        OK, BAD = "✓", "✗"
    except (UnicodeEncodeError, LookupError):
        OK, BAD = "PASS", "FAIL"
    name = col["info"].get("name", "Collection")
    print(f'ApiMan: running "{name}"' + (f' with "{env.get("name")}"' if env is not None else "") + (f' (folder "{args.folder}")' if args.folder else "")
          + (f", {iterations} iterations" if iterations > 1 else "")
          + (f", data from {Path(args.iteration_data).name} ({len(rows)} row{'s' * (len(rows) != 1)})" if with_data else ""))
    started, deadline = time.time(), time.time() + args.timeout

    def show(r):
        where = " / ".join([*r["path"], r["name"]])
        if r.get("skipped"):  # pm.execution.skipRequest(): never sent, so no status
            status = paint("2", "SKIPPED (not sent)")
        elif r["error"] or not isinstance(r.get("status"), int):
            status = paint("31", f"ERROR {r['error'] or 'no response'}")
        else:
            status = paint("32" if r["status"] < 400 else "33" if r["status"] < 500 else "31", f"{r['status']} {r['reason']}".strip())
        timing = f"  {r['timeMs']} ms" if r["timeMs"] is not None else ""
        which = iteration_label(r, iterations, with_data)
        print(f"\n{paint('1', where)}" + (f"  ({which})" if which else ""))
        print(f"  {r['method']} {r['url']}  {status}{timing}")
        for t in r["tests"]:
            if t["passed"] is False:
                print(f"  {paint('31', BAD)} {t['name']}" + (f"\n      {t['error']}" if t["error"] else ""))
            else:
                print(f"  {paint('32', OK) if t['passed'] else '-'} {t['name']}")
        for w in r["warnings"] + r["logs"]:
            print(f"  {paint('33', '!')} {w}")

    def check():
        if proc.poll() is not None:
            return f"the browser exited unexpectedly (code {proc.returncode})."
        if time.time() > deadline:
            return f"timed out after {args.timeout:g} s."
        return None

    results, outcome, report = [], None, None
    try:
        results, outcome, report = consume_run_events(http_handler.RUN_EVENTS, check, show)
    except KeyboardInterrupt:
        outcome = {"type": "fatal", "error": "interrupted."}
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
        srv.shutdown()

    tests = [t for r in results for t in r["tests"]]
    passed = sum(1 for t in tests if t["passed"] is True)
    failed = sum(1 for t in tests if t["passed"] is False)
    errors = sum(1 for r in results if r["error"])
    elapsed = time.time() - started
    if args.json:
        Path(args.json).write_text(json.dumps({"collection": name, "environment": env.get("name") if env is not None else None,
                                               "iterations": iterations,
                                               "iterationData": {"file": Path(args.iteration_data).name, "rows": len(rows)} if with_data else None,
                                               "passed": passed, "failed": failed, "requestErrors": errors, "seconds": round(elapsed, 3),
                                               "results": results, **({"error": outcome["error"]} if outcome["type"] == "fatal" else {})}, indent=2), encoding="utf-8")
    if args.junit:
        junit_report(results, name, args.junit, iterations, with_data)
    report_warning = write_html_report(report, args.html) if args.html else None
    print()
    if report_warning:
        print(paint("33", f"warning: {report_warning}"))
    if outcome["type"] == "fatal":
        print(paint("31", f"Run failed: {outcome['error']}"))
    skipped = sum(1 for r in results if r.get("skipped"))
    summary = (f"{len(results)} request{'s' * (len(results) != 1)}, {errors} failed to send"
               + (f", {skipped} skipped by scripts" if skipped else "") + f" · tests: {passed} passed, {failed} failed · {elapsed:.1f} s")
    print(paint("31" if failed or errors else "32", summary))
    tmp.cleanup()
    return 2 if outcome["type"] == "fatal" else 1 if failed or errors else 0
