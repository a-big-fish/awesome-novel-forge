from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from pipeline.errors import AuthorizationError
from pipeline.remote_access import RemoteAccessPolicy


class RemoteAccessTests(unittest.TestCase):
    def test_realpath_root_allows_children_and_rejects_outside_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "remote"; root.mkdir(); outside = Path(tmp) / "outside"; outside.mkdir()
            policy = RemoteAccessPolicy(root)
            self.assertEqual(policy.ensure_existing_book(root / "book"), (root / "book").resolve())
            with self.assertRaises(AuthorizationError): policy.inside(outside, "书目录")
            with self.assertRaises(AuthorizationError): policy.inside(root / ".." / "outside", "书目录")
            with self.assertRaises(AuthorizationError): policy.ensure_existing_book(root)

    def test_guest_routes_block_admin_and_publish_but_keep_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            policy = RemoteAccessPolicy(Path(tmp))
            policy.authorize_route("GET", "/api/pipeline/metrics")
            policy.authorize_route("GET", "/api/pipeline/setup/readiness")
            for method, path in [("POST", "/api/pipeline/setup/models"), ("POST", "/api/pipeline/workspaces/pick-directory"),
                                 ("POST", "/api/pipeline/books/book-1/delivery"), ("GET", "/api/pipeline/books/book-1/publisher"),
                                 ("POST", "/api/pipeline/books/book-1/release-profiles")]:
                with self.assertRaises(AuthorizationError): policy.authorize_route(method, path)


if __name__ == "__main__":
    unittest.main()
