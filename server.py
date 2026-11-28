#!/usr/bin/env python3
"""
ApiMan local server: a private, local Postman-style API client. Python standard library only.

    python3 server.py                      # http://127.0.0.1:5577, data in ./collections
    python3 server.py --data ~/my-apis     # keep collections + environments somewhere else
    python3 server.py --port 6000 --no-browser
    python3 server.py --ca-file ~/company-root-ca.pem   # internal HTTPS APIs signed by your company CA
    python3 server.py run api.json -e staging.json --junit report.xml   # run a collection headlessly (CI)
    python3 server.py run api.json -d rows.csv --html report.html       # ...once per data row, with an HTML report

Requests are sent from THIS machine, so they go through whatever VPN you are connected to.
Collections are Postman v2.1 JSON files; environments are Postman environment JSON files.

This file is only the entry point: the code is the backend/ package (backend/__init__.py lists its modules).
"""
from backend.main import main

if __name__ == "__main__":
    main()
