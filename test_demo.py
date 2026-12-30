"""Self-check for the demo (backend/demo.py): the made-up shop and the samples that call it. python3 test_demo.py"""
import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from backend import demo
from backend.stores import make_stores


def call(url, method="GET", body=None, token=None, host=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if host:
        req.add_header("Host", host)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


class DemoShopTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url = demo.start()

    @classmethod
    def tearDownClass(cls):
        demo.stop()

    def test_products(self):
        code, items = call(self.url + "/products")
        self.assertEqual((code, len(items)), (200, 5))
        self.assertEqual(call(self.url + "/products?category=books")[1][0]["category"], "books")
        self.assertEqual(call(self.url + "/products/p1")[1]["name"], "Mechanical keyboard")
        self.assertEqual(call(self.url + "/products/nope")[0], 404)

    def test_orders_need_a_token_and_check_their_input(self):
        self.assertEqual(call(self.url + "/orders", "POST", {"productId": "p1"})[0], 401)
        self.assertEqual(call(self.url + "/login", "POST", {"username": "demo", "password": "x"})[0], 401)
        token = call(self.url + "/login", "POST", {"username": "demo", "password": "demo"})[1]["token"]
        code, order = call(self.url + "/orders", "POST", {"productId": "p1", "quantity": 2}, token)
        self.assertEqual((code, order["total"]), (201, 158.0))
        self.assertEqual(call(self.url + "/orders", "POST", {"productId": "p9"}, token)[0], 400)
        self.assertEqual(call(self.url + "/orders", "POST", {"productId": "p1", "quantity": "2"}, token)[0], 400)
        self.assertEqual(call(self.url + "/orders", "POST", {"productId": "p5"}, token)[0], 409)  # out of stock
        self.assertIn(order, call(self.url + "/orders", token=token)[1])

    def test_answers_only_to_local_names(self):
        self.assertEqual(call(self.url + "/products", host="evil.example")[0], 421)


class DemoSamplesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.stores = make_stores(self.tmp.name)

    def tearDown(self):
        demo.stop()
        self.tmp.cleanup()

    def test_create_adds_each_sample_once_and_keeps_edits(self):
        r = demo.create(self.stores)
        env = self.stores["environments"].get(r["environmentId"])
        self.assertEqual(next(v["value"] for v in env["values"] if v["key"] == "baseUrl"), r["url"])
        col = self.stores["collections"].get(r["collectionId"])
        self.assertEqual(sum(len(f["item"]) for f in col["item"]), 8)
        robot = Path(self.tmp.name) / r["project"] / "tests" / "shop.robot"
        robot.write_text("*** Test Cases ***\nMine\n    No Operation\n", encoding="utf-8")
        again = demo.create(self.stores)
        self.assertEqual((again["collectionId"], again["environmentId"]), (r["collectionId"], r["environmentId"]))
        self.assertEqual(len(self.stores["collections"].list()), 1)
        self.assertIn("Mine", robot.read_text(encoding="utf-8"))  # never overwritten

    def test_resume_starts_the_shop_and_points_the_environment_at_it(self):
        r = demo.create(self.stores)
        demo.stop()
        env_store = self.stores["environments"]
        env = env_store.get(r["environmentId"])
        env["values"][0]["value"] = "http://127.0.0.1:1"  # a port from an earlier launch
        env_store.put(r["environmentId"], env)
        demo.resume(self.stores)
        url = next(v["value"] for v in env_store.get(r["environmentId"])["values"] if v["key"] == "baseUrl")
        self.assertEqual(call(url + "/products")[0], 200)

    def test_resume_does_nothing_without_the_demo(self):
        demo.resume(self.stores)
        self.assertIsNone(demo.SERVER)


if __name__ == "__main__":
    unittest.main()
