"""The demo: a small made-up shop API on a port of this computer, and the sample collection, environment and Robot
Framework project that call it, so a new user can try ApiMan in one click with nothing of their own.

The shop runs in this process on 127.0.0.1 only (a port of its own: ApiMan never sends requests to its own server).
Its data is fixed and made up; orders live in memory and are forgotten when ApiMan quits. It answers only to
127.0.0.1 / localhost names (DNS rebinding), runs nothing, and makes no requests.

    GET  /                  what the shop is
    GET  /products          five products (?category=books|desk|audio)
    GET  /products/{id}     one product, or 404
    POST /login             {"username": "demo", "password": "demo"} -> {"token": ...}; anything else -> 401
    GET  /orders            your orders (Authorization: Bearer <token>)
    POST /orders            {"productId": "p1", "quantity": 2} -> 201 with the order and its total

create() writes the samples into the data folder (apiman-demo/), once; running it again only points the environment
at the shop's current port. resume() starts the shop at launch when the demo environment exists.
"""
import json
import re
import secrets
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PREFERRED_PORT = 5610  # outside the desktop app's 5577-5596
FOLDER = "apiman-demo"
COLLECTION = "ApiMan demo"
ENVIRONMENT = "ApiMan demo"
ROBOT_DIR = "shop-tests"
MAX_BODY = 64 * 1024
MAX_ORDERS = 200

PRODUCTS = [
    {"id": "p1", "name": "Mechanical keyboard", "category": "desk", "price": 79.0, "stock": 12},
    {"id": "p2", "name": "Noise-cancelling headphones", "category": "audio", "price": 199.0, "stock": 4},
    {"id": "p3", "name": "Desk lamp", "category": "desk", "price": 35.5, "stock": 30},
    {"id": "p4", "name": "Clean Code", "category": "books", "price": 32.0, "stock": 8},
    {"id": "p5", "name": "The Pragmatic Programmer", "category": "books", "price": 41.0, "stock": 0},
]
LOCAL_HOST = re.compile(r"^(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$", re.I)

SERVER = None          # the running shop (ThreadingHTTPServer), or None
TOKENS = set()         # tokens handed out by /login
ORDERS = []            # orders placed since launch, newest last
LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server_version = "ApiManDemoShop"

    def log_message(self, *args):
        pass

    def _send(self, code, data):
        body = json.dumps(data, indent=2).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("The body is too large for the demo shop (64 KB).")
        raw = self.rfile.read(n) if n > 0 else b""
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            raise ValueError("Send a JSON body, with Content-Type: application/json.") from None
        if not isinstance(data, dict):
            raise ValueError("Send a JSON object.")
        return data

    def _signed_in(self):
        auth = self.headers.get("Authorization") or ""
        token = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        with LOCK:
            return token in TOKENS

    def _route(self, method):
        if not LOCAL_HOST.fullmatch(self.headers.get("Host") or ""):
            return self._send(421, {"error": "The demo shop answers only to 127.0.0.1 or localhost."})
        url = urllib.parse.urlsplit(self.path)
        path = url.path.rstrip("/") or "/"
        try:
            if method == "GET" and path == "/":
                return self._send(200, {"name": "ApiMan demo shop", "about": "Made-up data on this computer, for trying ApiMan.",
                                        "endpoints": ["GET /products", "GET /products/{id}", "POST /login", "GET /orders", "POST /orders"]})
            if method == "GET" and path == "/products":
                cat = urllib.parse.parse_qs(url.query).get("category", [""])[0]
                return self._send(200, [p for p in PRODUCTS if not cat or p["category"] == cat])
            m = re.fullmatch(r"/products/([^/]+)", path)
            if method == "GET" and m:
                p = next((p for p in PRODUCTS if p["id"] == urllib.parse.unquote(m.group(1))), None)
                return self._send(200, p) if p else self._send(404, {"error": f"No product with id {m.group(1)}."})
            if method == "POST" and path == "/login":
                body = self._body()
                if body.get("username") != "demo" or body.get("password") != "demo":
                    return self._send(401, {"error": "Wrong username or password. The demo account is demo / demo."})
                token = "demo-" + secrets.token_hex(12)
                with LOCK:
                    if len(TOKENS) > 1000:
                        TOKENS.clear()
                    TOKENS.add(token)
                return self._send(200, {"token": token, "expiresIn": 3600})
            if path == "/orders" and method in ("GET", "POST"):
                if not self._signed_in():
                    return self._send(401, {"error": "Log in first: send Authorization: Bearer <token from POST /login>."})
                if method == "GET":
                    with LOCK:
                        return self._send(200, list(ORDERS))
                body = self._body()
                p = next((p for p in PRODUCTS if p["id"] == body.get("productId")), None)
                qty = body.get("quantity", 1)
                if not p:
                    return self._send(400, {"error": "productId must be one of p1-p5."})
                if not isinstance(qty, int) or isinstance(qty, bool) or not 1 <= qty <= 99:
                    return self._send(400, {"error": "quantity must be a whole number from 1 to 99."})
                if p["stock"] < qty:
                    return self._send(409, {"error": f"Only {p['stock']} of {p['name']} in stock."})
                with LOCK:
                    order = {"id": f"o{len(ORDERS) + 1}", "productId": p["id"], "name": p["name"], "quantity": qty,
                             "total": round(p["price"] * qty, 2), "status": "placed"}
                    ORDERS.append(order)
                    del ORDERS[:-MAX_ORDERS]
                return self._send(201, order)
            return self._send(404, {"error": f"The demo shop has no {method} {path}. Try GET /products."})
        except ValueError as e:
            return self._send(400, {"error": str(e)})

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")


def start():
    """Start the shop if it isn't running; returns its base URL."""
    global SERVER
    with LOCK:
        if SERVER is None:
            try:
                srv = ThreadingHTTPServer(("127.0.0.1", PREFERRED_PORT), Handler)
            except OSError:  # the port is taken (another program, or another ApiMan's shop): any free one
                srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            srv.daemon_threads = True
            threading.Thread(target=srv.serve_forever, daemon=True, name="demo-shop").start()
            SERVER = srv
        return f"http://127.0.0.1:{SERVER.server_address[1]}"


def stop():
    global SERVER
    with LOCK:
        srv, SERVER = SERVER, None
    if srv:
        srv.shutdown()
        srv.server_close()


def _find(store, name):
    return next((d["id"] for d in store.list() if d["name"] == name and not d.get("error")), None)


def _point_env(env_store, env_id, url):
    env = env_store.get(env_id)
    values = env.get("values") or []
    row = next((v for v in values if isinstance(v, dict) and v.get("key") == "baseUrl"), None)
    if row and row.get("value") == url:
        return
    if row:
        row["value"] = url
    else:
        values.insert(0, {"key": "baseUrl", "value": url, "enabled": True})
    env["values"] = values
    env_store.put(env_id, env)


def resume(stores):
    """At launch: start the shop when the demo environment is in the data folder, and keep its baseUrl right."""
    env_id = _find(stores["environments"], ENVIRONMENT)
    if env_id:
        _point_env(stores["environments"], env_id, start())


def create(stores):
    """Start the shop and add the demo collection, environment and Robot project (each only if missing)."""
    url = start()
    cols, envs = stores["collections"], stores["environments"]
    cid = _find(cols, COLLECTION) or cols.create(collection(), folder=FOLDER)
    env_id = _find(envs, ENVIRONMENT) or envs.create(environment(url))
    _point_env(envs, env_id, url)
    project = Path(cols.root) / FOLDER / ROBOT_DIR
    for rel, text in ROBOT_FILES.items():
        p = project / rel
        if not p.exists():  # never overwrite a file the user has edited
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
    return {"url": url, "collectionId": cid, "environmentId": env_id, "project": f"{FOLDER}/{ROBOT_DIR}"}


# ---- the samples ----------------------------------------------------------------------------------------------

def _req(name, method, path, docs, tests="", body=None, auth=True, prerequest=""):
    r = {"method": method, "header": [], "url": "{{baseUrl}}" + path, "description": docs}
    if body is not None:
        r["header"] = [{"key": "Content-Type", "value": "application/json"}]
        r["body"] = {"mode": "raw", "raw": json.dumps(body, indent=2), "options": {"raw": {"language": "json"}}}
    if auth:
        r["auth"] = {"type": "bearer", "bearer": [{"key": "token", "value": "{{token}}", "type": "string"}]}
    events = []
    if prerequest:
        events.append({"listen": "prerequest", "script": {"type": "text/javascript", "exec": prerequest.strip().split("\n")}})
    if tests:
        events.append({"listen": "test", "script": {"type": "text/javascript", "exec": tests.strip().split("\n")}})
    return {"name": name, "request": r, "event": events, "response": []}


def collection():
    return {
        "info": {"name": COLLECTION, "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
                 "description": "A tour of ApiMan on a made-up shop that runs on this computer. Pick the **ApiMan demo** "
                                "environment, open a request and press Send (Ctrl/Cmd+Enter). Then try the Collection runner, "
                                "and the Robot Framework project in Automation."},
        "item": [
            {"name": "1. Browse", "item": [
                _req("List products", "GET", "/products",
                     "Every product. The tests below check the answer and save the first product's id as `productId` "
                     "for the next request: look at the Tests tab of the response.\n\nTry right-clicking a value in the "
                     "JSON response: you can turn it into a test or a variable without writing code.", auth=False, tests="""
pm.test('answers 200', () => pm.response.to.have.status(200));
const products = pm.response.json();
pm.test('lists five products', () => pm.expect(products).to.have.lengthOf(5));
pm.environment.set('productId', products[0].id);"""),
                _req("Get one product", "GET", "/products/{{productId}}",
                     "Uses `{{productId}}`, saved by *List products*. Hover the variable in the URL to see its value.", auth=False, tests="""
pm.test('answers 200', () => pm.response.to.have.status(200));
pm.test('has a price', () => pm.expect(pm.response.json().price).to.be.a('number'));"""),
                _req("Books only", "GET", "/products?category=books",
                     "Query parameters stay in step with the Params tab: change `category` to `desk` or `audio` there.", auth=False, tests="""
pm.test('only books', () => pm.response.json().forEach((p) => pm.expect(p.category).to.eql('books')));"""),
                _req("A product that doesn't exist", "GET", "/products/nope",
                     "A 404 on purpose: the test expects it, so it passes.", auth=False, tests="""
pm.test('answers 404', () => pm.response.to.have.status(404));"""),
            ]},
            {"name": "2. Order", "item": [
                _req("Log in", "POST", "/login", "Logs in as demo / demo (from the environment) and saves the token as `token`, "
                     "which the next requests send as a Bearer token (see their Auth tab).",
                     body={"username": "{{username}}", "password": "{{password}}"}, auth=False, tests="""
pm.test('answers 200', () => pm.response.to.have.status(200));
pm.environment.set('token', pm.response.json().token);"""),
                _req("Place an order", "POST", "/orders", "Needs the token from *Log in*. The test checks the total.",
                     body={"productId": "{{productId}}", "quantity": 2}, tests="""
pm.test('answers 201', () => pm.response.to.have.status(201));
pm.test('total is price x quantity', () => pm.expect(pm.response.json().total).to.be.above(0));"""),
                _req("My orders", "GET", "/orders", "The orders placed since ApiMan started.", tests="""
pm.test('answers 200', () => pm.response.to.have.status(200));"""),
                _req("Order without logging in", "POST", "/orders", "No token: the shop refuses with 401, as the test expects.",
                     body={"productId": "p1", "quantity": 1}, auth=False, tests="""
pm.test('refused without a token', () => pm.response.to.have.status(401));"""),
            ]},
        ],
    }


def environment(url):
    return {"name": ENVIRONMENT, "values": [
        {"key": "baseUrl", "value": url, "enabled": True},
        {"key": "username", "value": "demo", "enabled": True},
        {"key": "password", "value": "demo", "enabled": True},
        {"key": "productId", "value": "p1", "enabled": True},
        {"key": "token", "value": "", "enabled": True},
    ]}


ROBOT_FILES = {
    "README.md": """# Demo: Robot Framework tests for the ApiMan demo shop

Open **Automation** in ApiMan, pick the **ApiMan demo** environment and press **Run**: every test, keyword and
HTTP call appears as it runs. `${baseUrl}`, `${username}` and `${password}` come from the environment.

Needs Robot Framework and RequestsLibrary in a Python ApiMan can find (a `.venv` in this folder works):

    python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
""",
    "requirements.txt": "robotframework\nrobotframework-requests\n",
    "tests/shop.robot": """*** Settings ***
Documentation     API tests for the ApiMan demo shop. Pick the "ApiMan demo" environment in ApiMan and press Run.
Library           RequestsLibrary
Library           Collections
Suite Setup       Create Session    shop    ${baseUrl}

*** Variables ***
${baseUrl}        http://127.0.0.1:5610
${username}       demo
${password}       demo

*** Test Cases ***
Products Are Listed
    [Tags]    smoke
    ${resp}=    GET On Session    shop    /products
    Length Should Be    ${resp.json()}    5

A Product Can Be Read
    [Tags]    smoke
    ${resp}=    GET On Session    shop    /products/p1
    Should Be Equal    ${resp.json()}[name]    Mechanical keyboard

An Unknown Product Is Not Found
    GET On Session    shop    /products/nope    expected_status=404

Books Can Be Filtered
    ${params}=    Create Dictionary    category=books
    ${resp}=    GET On Session    shop    /products    params=${params}
    FOR    ${product}    IN    @{resp.json()}
        Should Be Equal    ${product}[category]    books
    END

An Order Can Be Placed
    ${headers}=    Log In
    ${body}=    Create Dictionary    productId=p1    quantity=${2}
    ${resp}=    POST On Session    shop    /orders    json=${body}    headers=${headers}    expected_status=201
    Should Be Equal As Numbers    ${resp.json()}[total]    158

Orders Need A Token
    ${body}=    Create Dictionary    productId=p1    quantity=${1}
    POST On Session    shop    /orders    json=${body}    expected_status=401

*** Keywords ***
Log In
    [Documentation]    Logs in and returns the Authorization header for the next calls.
    ${body}=    Create Dictionary    username=${username}    password=${password}
    ${resp}=    POST On Session    shop    /login    json=${body}
    ${headers}=    Create Dictionary    Authorization=Bearer ${resp.json()}[token]
    RETURN    ${headers}
""",
}
