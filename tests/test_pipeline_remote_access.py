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
            book = root / "books" / "book-one"
            book.mkdir(parents=True)
            self.assertEqual(policy.ensure_existing_book(book), book.resolve())
            with self.assertRaises(AuthorizationError): policy.inside(outside, "书目录")
            with self.assertRaises(AuthorizationError): policy.inside(root / ".." / "outside", "书目录")
            with self.assertRaises(AuthorizationError): policy.ensure_existing_book(root)

    def test_guest_routes_block_admin_and_publish_but_keep_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            policy = RemoteAccessPolicy(Path(tmp))
            policy.authorize_route("GET", "/api/pipeline/metrics")
            for method, path in [("GET", "/api/pipeline/setup/readiness"),
                                 ("POST", "/api/pipeline/setup/models"), ("POST", "/api/pipeline/workspaces/pick-directory"),
                                 ("POST", "/api/pipeline/books/book-1/delivery"), ("GET", "/api/pipeline/books/book-1/publisher"),
                                 ("POST", "/api/pipeline/books/book-1/release-profiles")]:
                with self.assertRaises(AuthorizationError): policy.authorize_route(method, path)

    def test_guest_document_whitelist_and_protected_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            policy = RemoteAccessPolicy(Path(tmp))
            for method, path in [
                ("GET", "/api/pipeline/books/book-1/documents"),
                ("GET", "/api/pipeline/books/book-1/documents/content?path=设定/人物卡.md"),
                ("POST", "/api/pipeline/books/book-1/documents/save"),
            ]:
                policy.authorize_route(method, path)
            for method, path in [
                ("POST", "/api/pipeline/books/book-1/documents/delete"),
                ("GET", "/api/pipeline/books/book-1/documents/content?path=a&path=b"),
                ("GET", "/api/pipeline/writing-runs/run-1/final-message"),
                ("POST", "/api/pipeline/books/book-1/continue-authorizations"),
                ("POST", "/api/pipeline/books/book-1/integrity/restore"),
                ("GET", "/api/pipeline/books/book-1/export?path=book-1"),
                ("GET", "/api/pipeline/future"),
                ("GET", "/api/pipeline/books/book-1/global-reviews"),
                ("POST", "/api/pipeline/books/book-1/global-reviews"),
                ("GET", "/api/pipeline/global-reviews/review-1"),
                ("GET", "/api/pipeline/books/book-1/supervisors"),
                ("POST", "/api/pipeline/books/book-1/supervisors"),
                ("GET", "/api/pipeline/supervisors/supervisor-1"),
                ("GET", "/api/pipeline/logs"),
                ("GET", "/api/pipeline/books/book-1/release-profile"),
                ("POST", "/api/pipeline/books/book-1/release-profile/generate"),
                ("GET", "/api/pipeline/books/book-1/publisher/share"),
                ("GET", "/api/pipeline/books/book-1/publisher/setup"),
                ("GET", "/api/pipeline/books/book-1/locks"),
                ("POST", "/api/pipeline/books/book-1/rename"),
                ("POST", "/api/pipeline/setup/actions"),
            ]:
                with self.assertRaises(AuthorizationError):
                    policy.authorize_route(method, path)

    def test_guest_routes_block_settings_and_market_but_keep_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            policy = RemoteAccessPolicy(Path(tmp))
            policy.authorize_route("GET", "/api/pipeline/metrics")
            for method, path in [
                ("GET", "/api/pipeline/settings"),
                ("POST", "/api/pipeline/settings/publisher"),
                ("GET", "/api/pipeline/market/workbench?kind=market"),
                ("GET", "/api/pipeline/market/jobs/1"),
                ("GET", "/api/pipeline/market/resources?workers=2&mode=http"),
                ("POST", "/api/pipeline/market/jobs"),
                ("POST", "/api/pipeline/market/jobs/1/cancel"),
                ("POST", "/api/pipeline/market/generate"),
                ("GET", "/api/pipeline/market/legacy-state"),
                ("GET", "/api/pipeline/market/reports"),
                ("GET", "/api/pipeline/market/reference"),
            ]:
                with self.assertRaises(AuthorizationError):
                    policy.authorize_route(method, path)


if __name__ == "__main__":
    unittest.main()
