from __future__ import annotations
import json
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from pipeline.publishing import PublishingBridge, book_draft_from_profile
from pipeline.publisher import PublisherSubmission
from pipeline.store import PipelineStore, canonical_json, now
from pipeline.errors import ConflictError, NotFoundError

FIELDS = {"book_title":"退场之后，我重新入局","pen_name":"泥好世界","mode":"完本模式","audience":"女频","protagonist1":"乔宁","protagonist2":"赵闻","synopsis":"简介"*30,"reading_tags":{"主分类":"职场婚恋","主题":"职场商战、现代言情","角色":"女强","情节":"职场"},"content_tags":{"情节":"逆袭、经营建设","情感":"1v1、日久生情","人设":"高智商、高智反派","世界观":""},"pending_author":"","pending_platform":""}


class FakeGateway:
    def __init__(self):
        self.submits=[]; self.jobs={"job-1":{"id":"job-1","state":"SUCCEEDED","result":{"ready_to_create":True,"cover_status":"PLATFORM_TEMPLATE_CONFIRMED","prepared_job":"prep-1"}}}
    def connection(self): return {"connected":True,"account_name":"泥好世界","books":[]}
    def capabilities(self): return SimpleNamespace(platform_auto_cover=True,persistent_idempotency=True,version="0.4.0")
    def submit(self, operation, payload, *, idempotency_key):
        self.submits.append((operation,payload,idempotency_key)); return PublisherSubmission("job-1",False)
    def find_by_request(self,key): return self.jobs["job-1"] if self.submits else None
    def get_job(self,job_id): return self.jobs[job_id]


class PublishingBridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); root=Path(self.tmp.name); self.book_dir=root/"book"; (self.book_dir/"正文").mkdir(parents=True)
        self.store=PipelineStore(root/"db.sqlite3"); self.book=self.store.create_book(title="测试书",directory=self.book_dir)
        self.profile_id="release-test"; self.gateway=FakeGateway()
        with self.store.transaction() as db:
            db.execute("INSERT INTO release_profiles(id,book_id,version,status,file_path,raw_sha256,fields_json,cover_prompt,cover_strategy,created_at,confirmed_at,confirmed_by,request_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (self.profile_id,self.book["id"],1,"confirmed",str(root/"发布资料.md"),"sha",canonical_json({"fields":FIELDS}),"现代职场封面","platform_auto_cover",now(),now(),"author","seed-profile"))
        self.bridge=PublishingBridge(self.store,self.gateway)

    def tearDown(self): self.tmp.cleanup()

    def test_mapping_requires_confirmed_complete_platform_auto_and_no_local_cover(self):
        with self.store.transaction() as db:
            p=dict(db.execute("SELECT * FROM release_profiles WHERE id=?",(self.profile_id,)).fetchone())
        p["fields"]=__import__("json").loads(p["fields_json"])
        draft=book_draft_from_profile(p)
        self.assertEqual(draft["mode"],"完本模式"); self.assertEqual(draft["cover_mode"],"platform_auto"); self.assertEqual(draft["cover_id"],"")
        self.assertEqual(draft["reading"]["主题"],["职场商战","现代言情"]); self.assertEqual(draft["content"]["人设"],["高智商","高智反派"])
        p["status"]="draft"
        with self.assertRaises(Exception): book_draft_from_profile(p)

    def test_prepare_is_persistent_idempotent_and_retry_does_not_resubmit(self):
        first=self.bridge.prepare_book(self.book["id"],request_id="request-a")
        self.assertEqual(len(self.gateway.submits),1)
        op,payload,key=self.gateway.submits[0]
        self.assertEqual(op,"book_setup_prepare"); self.assertEqual(payload["draft"]["mode"],"完本模式"); self.assertEqual(payload["draft"]["cover_mode"],"platform_auto"); self.assertFalse(payload["draft"]["cover_id"])
        again=self.bridge.prepare_book(self.book["id"],request_id="request-b")
        self.assertEqual(again["id"],first["id"]); self.assertEqual(len(self.gateway.submits),1)
        refreshed=self.bridge.refresh_operation(first["id"])
        self.assertEqual(refreshed["state"],"SUCCEEDED"); self.assertTrue(refreshed["result"]["result"]["ready_to_create"]); self.assertEqual(refreshed["prepared_job"],"prep-1")
        self.assertNotIn("created",refreshed["result"]["result"])

    def test_pen_name_mismatch_blocks_before_submit(self):
        with self.store.transaction() as db:
            p=dict(db.execute("SELECT * FROM release_profiles WHERE id=?",(self.profile_id,)).fetchone()); p["fields"]=__import__("json").loads(p["fields_json"])
        self.gateway.connection=lambda: {"connected":True,"account_name":"别的笔名","books":[]}
        with self.assertRaisesRegex(Exception,"笔名与发布器当前账号不一致"):
            self.bridge.prepare_book(self.book["id"],request_id="wrong-name")
        self.assertEqual(self.gateway.submits,[])

    def test_publication_overview_projects_confirmed_profile_and_platform_link(self):
        with self.store.transaction() as db:
            db.execute("UPDATE books SET platform_book_id=?,platform_title=?,platform_book_mode=? WHERE id=?",
                       ("123456", "测试书", "完本模式", self.book["id"]))
        info=self.bridge.publication_overview(self.book["id"])
        self.assertEqual(info["profile"]["status"],"confirmed")
        self.assertEqual(info["profile"]["book_title"],FIELDS["book_title"])
        self.assertEqual(info["platform_book"],{"id":"123456","title":"测试书","mode":"完本模式"})
        self.assertTrue(info["gateway"]["available"] and info["gateway"]["connected"])
        self.assertTrue(info["gateway"]["platform_auto_cover"])
        self.assertEqual(info["operations"],[])
        with self.assertRaisesRegex(ConflictError,"已关联平台作品"):
            self.bridge.prepare_book(self.book["id"],request_id="already-created")

    def test_write_only_book_never_enters_publication_module(self):
        with self.store.transaction() as db:
            db.execute("UPDATE books SET publish_enabled=0 WHERE id=?", (self.book["id"],))
        info = self.bridge.publication_overview(self.book["id"])
        self.assertFalse(info["publish_enabled"])
        with self.assertRaisesRegex(ConflictError, "仅写作"):
            self.bridge.prepare_book(self.book["id"], request_id="write-only-prepare")
        self.assertEqual(self.gateway.submits, [])

    def test_integrated_create_plan_and_batch_use_persistent_keys_and_receipts(self):
        prepared = self.bridge.prepare_book(self.book["id"], request_id="flow-prepare")
        self.bridge.refresh_operation(prepared["id"])
        # 确认文字必须匹配；refresh 前未明确 CREATED 不写平台作品关联。
        with self.assertRaisesRegex(Exception, "创建确认"):
            self.bridge.create_book(self.book["id"], confirmation="确认创建", request_id="bad-confirm")
        created = self.bridge.create_book(self.book["id"], confirmation=f"确认创建《{FIELDS['book_title']}》", request_id="flow-create")
        self.gateway.jobs["job-1"] = {"id":"job-1","state":"SUCCEEDED","result":{"state":"CREATED","created":True,"book_id":"123456","title":FIELDS["book_title"],"published":False}}
        self.bridge.refresh_operation(created["id"])
        self.assertEqual(self.store.get_book(self.book["id"])["platform_book_id"], "123456")
        self.assertEqual([s[0] for s in self.gateway.submits], ["book_setup_prepare", "book_create"])
        # 完本计划。
        plan_actions = [{"chapter_no": n, "kind": "CREATE", "volume": "第一卷：默认"} for n in range(1, 11)]
        self.gateway.jobs["job-1"] = {"id":"job-1","state":"SUCCEEDED","result":{"web_plan_id":"p"*32,"blocked":False,"actions":plan_actions,"effective_range":{"start":1,"end":10},"platform_book_mode":"完本模式"}}
        plan = self.bridge.plan_book(self.book["id"], request_id="flow-plan")
        self.bridge.refresh_operation(plan["id"])
        self.assertEqual(self.gateway.submits[-1][0], "plan")
        self.assertEqual(self.gateway.submits[-1][1]["settings"]["publish_mode"], "complete")
        self.assertEqual(self.gateway.submits[-1][1]["settings"]["volume"], "第一卷：默认")
        # 批次必须用计划回执和准确确认文字，提交后逐章回执可查。
        with self.assertRaisesRegex(Exception, "确认文字"):
            self.bridge.submit_batch(self.book["id"], plan_id="p"*32, chapters=list(range(1, 11)), confirmation="提交", request_id="bad-batch")
        self.gateway.jobs["job-1"] = {"id":"job-1","state":"SUCCEEDED","result":{"total":10,"items":[{"chapter_no":n,"state":"DONE","result":{"state":"UNDER_REVIEW","remote_id":str(n)}} for n in range(1,11)]}}
        batch = self.bridge.submit_batch(self.book["id"], plan_id="p"*32, chapters=list(range(1, 11)), confirmation="串行提交 10 章：1、2、3、4、5、6、7、8、9、10", request_id="flow-batch")
        done = self.bridge.refresh_operation(batch["id"])
        self.assertEqual(done["state"], "SUCCEEDED")
        self.assertEqual(len(done["result"]["result"]["items"]), 10)
        info = self.bridge.publication_overview(self.book["id"])
        self.assertEqual(len(info["operations"]), 4)
        self.assertEqual(info["platform_book"]["id"], "123456")

    def test_current_book_share_only_current_book_and_safe_fields(self):
        root = Path(self.tmp.name)
        other_dir = root / "other-book"; other_dir.mkdir()
        other = self.store.create_book(title="B-SECRET-TITLE", directory=other_dir)
        confirmed_fields = {**FIELDS, "api_key": "sk-secret", "cookies": "cookie-secret",
                            "raw_logs": "raw-log-secret", "other_books": [{"title": "OTHER-BOOK-SECRET"}]}
        draft_fields = {**FIELDS, "book_title": "B-DRAFT-TITLE", "api_key": "sk-secret",
                        "cookies": "cookie-secret", "raw_logs": "raw-log-secret",
                        "other_books": [{"title": "OTHER-BOOK-SECRET"}]}
        with self.store.transaction() as db:
            db.execute("UPDATE release_profiles SET fields_json=? WHERE id=?",
                       (canonical_json({"fields": confirmed_fields}), self.profile_id))
            db.execute(
                "INSERT INTO release_profiles(id,book_id,version,status,file_path,raw_sha256,fields_json,cover_prompt,cover_strategy,created_at,request_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("release-b", other["id"], 1, "draft", str(root / "b.md"), "sha-b",
                 canonical_json({"fields": draft_fields}), "封面", "platform_auto_cover", now(), "draft-profile-b"),
            )
            db.execute("UPDATE books SET platform_book_id=?,platform_title=?,platform_book_mode=? WHERE id=?",
                       ("123456", "平台书名", "完本模式", self.book["id"]))
            db.execute("INSERT INTO proposals(id,book_id,version,status,payload_json,digest,created_at) VALUES(?,?,?,?,?,?,?)",
                       ("prop-a", self.book["id"], 1, "confirmed", "{}", "digest-a", now()))
            db.execute("INSERT INTO proposals(id,book_id,version,status,payload_json,digest,created_at) VALUES(?,?,?,?,?,?,?)",
                       ("prop-b", other["id"], 1, "confirmed", "{}", "digest-b", now()))
            db.execute("INSERT INTO artifact_versions(id,book_id,kind,version_digest,manifest_json,created_at) VALUES(?,?,?,?,?,?)",
                       ("art-a", self.book["id"], "draft", "digest-a", "{}", now()))
            db.execute("INSERT INTO artifact_versions(id,book_id,kind,version_digest,manifest_json,created_at) VALUES(?,?,?,?,?,?)",
                       ("art-b", other["id"], "draft", "digest-b", "{}", now()))
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,artifact_version_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                ("run-approved", self.book["id"], "prop-a", "drafting", "[1,2,3]", "approved", "art-a", now()),
            )
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,artifact_version_id,superseded_by_run_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                ("run-superseded", self.book["id"], "prop-a", "drafting", "[9]", "approved", "art-a", "run-approved", now()),
            )
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,created_at) VALUES(?,?,?,?,?,?,?)",
                ("run-pending", self.book["id"], "prop-a", "drafting", "[4,5]", "awaiting_review", now()),
            )
            db.execute(
                "INSERT INTO writing_runs(id,book_id,proposal_id,mode,target_chapters_json,status,artifact_version_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                ("run-b", other["id"], "prop-b", "drafting", "[7]", "approved", "art-b", now()),
            )
        share = self.bridge.current_book_share(self.book["id"])
        self.assertEqual(share["contract"], "penzhen-current-book@1")
        self.assertEqual(share["book"], {"id": self.book["id"], "title": "测试书", "directory": self.book["directory"]})
        self.assertEqual(share["release_profile"]["book_title"], FIELDS["book_title"])
        self.assertEqual(share["platform"], {"book_id": "123456", "title": "平台书名", "mode": "完本模式"})
        self.assertEqual(share["gate"], {"approved_chapters": [1, 2, 3], "pending": [4, 5]})
        self.assertEqual(share["excluded"], ["other_books", "model_config", "api_keys", "cookies", "raw_logs"])
        self.assertIn("online=true", share["diagnostics"]["summary"])
        self.assertIn("connected=true", share["diagnostics"]["summary"])
        self.assertIn("logged_in=true", share["diagnostics"]["summary"])
        serialized = json.dumps(share, ensure_ascii=False)
        for secret in ("B-SECRET-TITLE", other["directory"], "B-DRAFT-TITLE", "sk-secret",
                       "cookie-secret", "raw-log-secret", "OTHER-BOOK-SECRET"):
            self.assertNotIn(secret, serialized)
        # 只有草稿的书不共享任何发布资料字段。
        other_share = self.bridge.current_book_share(other["id"])
        self.assertIsNone(other_share["release_profile"])
        self.assertEqual(other_share["gate"], {"approved_chapters": [7], "pending": []})
        self.assertNotIn("B-DRAFT-TITLE", json.dumps(other_share, ensure_ascii=False))
        with self.assertRaises(NotFoundError):
            self.bridge.current_book_share("missing-book")


if __name__=="__main__": unittest.main()
