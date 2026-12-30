from __future__ import annotations

import tempfile
import unittest
import json
from pathlib import Path

from pipeline.codex_adapter import CodexRunOutcome
from pipeline.codex_runtime import API_KEY_ENV, load_codex_runtime
from pipeline.errors import ConflictError, ValidationError
from pipeline.proposals import (
    CodexProposalGenerator,
    EMPTY_IDEA_PLACEHOLDER,
    EMPTY_IDEA_SUMMARY,
    FakeProposalGenerator,
    ProposalService,
    validate_proposal_draft,
)
from pipeline.store import PipelineStore


class ProposalServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        book_dir = self.base / "book"
        book_dir.mkdir()
        self.store = PipelineStore(self.base / "pipeline.db")
        self.book = self.store.create_book(title="提案测试", directory=book_dir)
        self.generator = FakeProposalGenerator()
        self.service = ProposalService(self.store, self.generator)

    def tearDown(self):
        self.tmp.cleanup()

    def generate(self, request_id="gen-1", idea="一个关于主动选择与重新开始的故事"):
        return self.service.generate(self.book["id"], idea=idea, request_id=request_id)

    def test_generate_draft_has_no_market_dependency_and_records_input(self):
        draft = self.generate()
        self.assertEqual(draft["status"], "draft")
        self.assertIsNone(draft["market_intel_ref"])
        self.assertEqual(draft["payload"]["answers"], [])
        self.assertEqual(draft["payload"]["idea"], "一个关于主动选择与重新开始的故事")
        self.assertIsNone(draft["confirmed_at"])
        self.assertEqual(len(self.generator.calls), 1)
        self.assertEqual(self.generator.calls[0]["answers"], [])
        self.assertEqual(self.generator.calls[0]["workdir"], Path(self.book["directory"]))
        validate_proposal_draft(draft["payload"]["draft"])
        self.assertEqual(self.store.list_events(book_id=self.book["id"])[-1]["kind"], "proposal.draft_generated")

    def test_generate_is_idempotent_and_same_request_with_new_idea_conflicts(self):
        first = self.generate()
        second = self.generate()
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(self.generator.calls), 1)
        self.assertEqual(len(self.service.list_for_book(self.book["id"])), 1)
        with self.assertRaises(ConflictError):
            self.generate(idea="另一个完全不同的想法")

    def test_invalid_generated_draft_is_not_persisted(self):
        class InvalidGenerator:
            def generate(self, *, idea, answers, request_id, workdir=None, previous_draft=None,
                         instruction=None, market_reference=None):
                return {"schema_version": 1, "idea_summary": idea}

        with self.assertRaises(ValidationError):
            ProposalService(self.store, InvalidGenerator()).generate(
                self.book["id"], idea="想法", request_id="bad-gen"
            )
        bad = FakeProposalGenerator(error="模型失败")
        with self.assertRaises(Exception):
            ProposalService(self.store, bad).generate(self.book["id"], idea="想法", request_id="failed-gen")
        self.assertEqual(self.service.list_for_book(self.book["id"]), [])

    def test_answers_create_new_draft_and_old_is_superseded(self):
        draft = self.generate()
        answered = self.service.answer(
            draft["id"],
            answers=[{"question_id": "pov", "answer": "第一人称"}],
            request_id="answer-1",
        )
        self.assertNotEqual(draft["id"], answered["id"])
        self.assertEqual(answered["version"], 2)
        self.assertEqual(answered["parent_id"], draft["id"])
        self.assertEqual(answered["payload"]["answers"], [{"question_id": "pov", "answer": "第一人称"}])
        self.assertEqual(self.service.get(draft["id"])["status"], "superseded")
        with self.assertRaises(ConflictError):
            self.service.answer(draft["id"], answers=[{"question_id": "tone", "answer": "强烈外放"}], request_id="old-draft")
        with self.assertRaises(ValidationError):
            self.service.answer(answered["id"], answers=[{"question_id": "unknown", "answer": "x"}], request_id="bad-q")

    def test_confirm_requires_all_answers_or_explicit_accept_all_recommended(self):
        draft = self.generate()
        with self.assertRaisesRegex(ValidationError, "尚有未回答问题"):
            self.service.confirm(draft["id"], request_id="confirm-too-soon")
        with self.assertRaises(ValidationError):
            self.service.answer(draft["id"], answers=[{"question_id": "pov", "answer": "  "}], request_id="blank")
        confirmed = self.service.confirm(draft["id"], request_id="confirm-recommended", accept_recommended=True)
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertIsNotNone(confirmed["confirmed_at"])
        answers = {a["question_id"]: a["answer"] for a in confirmed["payload"]["answers"]}
        self.assertEqual(answers, {"pov": "第三人称限知", "tone": "克制但有张力"})
        self.assertIsNone(confirmed["payload"]["market_intel_ref"])
        self.assertEqual(self.store.list_events(book_id=self.book["id"])[-1]["kind"], "proposal.confirmed")
        # 重放同请求返回原确认，不因字段已改变再报状态错误。
        repeated = self.service.confirm(draft["id"], request_id="confirm-recommended", accept_recommended=True)
        self.assertEqual(repeated["id"], confirmed["id"])

    def test_confirm_explicit_answers_conflicts_on_changed_confirmation_payload(self):
        draft = self.generate()
        answered = self.service.answer(
            draft["id"],
            answers=[
                {"question_id": "pov", "answer": "第三人称限知"},
                {"question_id": "tone", "answer": "强烈外放"},
            ],
            request_id="answers-explicit",
        )
        confirmed = self.service.confirm(answered["id"], request_id="confirm-explicit")
        self.assertEqual({a["question_id"]: a["answer"] for a in confirmed["payload"]["answers"]}["tone"], "强烈外放")
        with self.assertRaises(ConflictError):
            self.service.confirm(answered["id"], request_id="confirm-explicit", accept_recommended=True)
        with self.assertRaises(ConflictError):
            self.service.confirm(draft["id"], request_id="confirm-superseded")

    def test_new_confirmed_version_supersedes_previous_but_keeps_history(self):
        draft = self.generate()
        confirmed = self.service.confirm(draft["id"], request_id="c1", accept_recommended=True)
        revised = self.service.generate(self.book["id"], idea="一个新方向", request_id="gen-2")
        self.assertEqual(revised["version"], 2)
        newer = self.service.confirm(revised["id"], request_id="c2", accept_recommended=True)
        self.assertEqual(newer["status"], "confirmed")
        old = self.service.get(confirmed["id"])
        self.assertEqual(old["status"], "superseded")
        self.assertEqual(len(self.service.list_for_book(self.book["id"])), 2)

    def test_empty_idea_is_allowed_and_extra_market_fields_are_rejected_by_validator(self):
        draft = self.service.generate(self.book["id"], idea="   ", request_id="empty")
        self.assertEqual(draft["payload"]["idea"], "")
        self.assertEqual(self.generator.calls[-1]["idea"], "")
        replay = self.service.generate(self.book["id"], idea="", request_id="empty")
        self.assertEqual(replay["id"], draft["id"])
        self.assertEqual(len(self.generator.calls), 1)
        draft = self.generator.generate(idea="x", answers=[], request_id="direct")
        with self.assertRaises(ValidationError):
            validate_proposal_draft({**draft, "market_intel_report": {"made_up": True}})

    def test_recommended_explanation_is_normalized_only_when_option_prefix_is_unique(self):
        draft = self.generator.generate(idea="x", answers=[], request_id="normalize")
        draft["questions"][0]["recommended"] = draft["questions"][0]["options"][0] + "：这样更贴合快节奏"
        normalized = validate_proposal_draft(draft)
        self.assertEqual(normalized["questions"][0]["recommended"], normalized["questions"][0]["options"][0])
        draft = self.generator.generate(idea="x", answers=[], request_id="normalize")
        draft["questions"][0]["recommended"] = "完全不属于选项"
        with self.assertRaises(ValidationError):
            validate_proposal_draft(draft)

    def test_real_generator_uses_book_workdir_and_forced_project_gateway(self):
        config = self.base / "model-test.json"
        config.write_text(json.dumps({
            "USE_LOCAL_CODEX": False, "BASEURL": "https://gateway.example/v1",
            "APIKEY": "not-a-real-secret", "MODELS": ["test-model"],
        }), encoding="utf-8")
        runtime = load_codex_runtime(config)

        class CaptureAdapter:
            def __init__(self): self.requests = []
            def run(self, request):
                self.requests.append(request)
                raw = FakeProposalGenerator().generate(idea="x", answers=[], request_id="capture")
                return CodexRunOutcome(
                    state="succeeded", returncode=0, session_id="proposal-session", tokens=1,
                    last_message_path=request.last_message_path, events_path=request.events_path,
                    stderr_path=request.stderr_path, last_message=json.dumps(raw), error=None,
                )

        adapter = CaptureAdapter()
        generator = CodexProposalGenerator(
            artifact_root=self.base / "proposal-artifacts", adapter=adapter, runtime_loader=lambda: runtime,
        )
        generator.generate(idea="在用户选定的目录写作", answers=[], request_id="cwd-test", workdir=Path(self.book["directory"]))
        request = adapter.requests[0]
        self.assertEqual(request.cwd, Path(self.book["directory"]).resolve())
        self.assertNotEqual(request.cwd, self.base / "proposal-artifacts" / "cwd-test")
        self.assertIn("--ignore-user-config", request.extra_args)
        self.assertIn("--model", request.extra_args)
        self.assertIn("test-model", request.extra_args)
        self.assertNotEqual(Path(request.env["CODEX_HOME"]), Path.home() / ".codex")
        self.assertEqual(request.env[API_KEY_ENV], "not-a-real-secret")

    def test_real_generator_accepts_empty_idea_and_sends_placeholder_prompt(self):
        config = self.base / "model-test-empty.json"
        config.write_text(json.dumps({
            "USE_LOCAL_CODEX": False, "BASEURL": "https://gateway.example/v1",
            "APIKEY": "not-a-real-secret", "MODELS": ["test-model"],
        }), encoding="utf-8")
        runtime = load_codex_runtime(config)

        class CaptureAdapter:
            def __init__(self): self.requests = []
            def run(self, request):
                self.requests.append(request)
                raw = FakeProposalGenerator().generate(idea="", answers=[], request_id="capture-empty")
                return CodexRunOutcome(
                    state="succeeded", returncode=0, session_id="proposal-session", tokens=1,
                    last_message_path=request.last_message_path, events_path=request.events_path,
                    stderr_path=request.stderr_path, last_message=json.dumps(raw), error=None,
                )

        adapter = CaptureAdapter()
        generator = CodexProposalGenerator(
            artifact_root=self.base / "proposal-artifacts-empty", adapter=adapter, runtime_loader=lambda: runtime,
        )
        result = generator.generate(
            idea="", answers=[], request_id="empty-idea", workdir=Path(self.book["directory"])
        )
        self.assertEqual(result["idea_summary"], EMPTY_IDEA_SUMMARY)
        self.assertIn(EMPTY_IDEA_PLACEHOLDER, adapter.requests[0].prompt)

    def test_confirmed_proposal_can_be_revised_with_free_natural_language(self):
        original = self.generate()
        confirmed = self.service.confirm(original["id"], request_id="confirm-original", accept_recommended=True)
        self.assertEqual(confirmed["status"], "confirmed")
        revised = self.service.revise(
            self.book["id"], instruction="主角改成更主动的女性，把规则改成不能改动重大锚点，并调整男主设定。",
            request_id="revise-by-language",
        )
        self.assertEqual(revised["version"], 2)
        self.assertEqual(revised["status"], "draft")
        self.assertEqual(self.service.get(original["id"])["status"], "superseded")
        call = self.generator.calls[-1]
        self.assertIn("主角改成更主动的女性", call["instruction"])
        self.assertIsNotNone(call["previous_draft"])
        self.assertEqual(revised["payload"]["idea"], original["payload"]["idea"])
        self.assertEqual(len(revised["payload"]["revision_history"]), 1)
        self.assertIn("不能改动重大锚点", revised["payload"]["revision_history"][0]["instruction"])
        # 新版本不是“确认即锁死”：确认后还能继续提交自然语言修改。
        again_confirmed = self.service.confirm(revised["id"], request_id="confirm-revised", accept_recommended=True)
        self.assertEqual(again_confirmed["status"], "confirmed")
        third = self.service.revise(self.book["id"], instruction="把书名候选再改得冷峻一点", request_id="revise-again")
        self.assertEqual(third["version"], 3)
        self.assertEqual(third["status"], "draft")

    def test_optional_market_reference_reaches_generator_survives_answers_confirm_and_revise(self):
        ref = {"provider": "platform-radar-markdown", "title": "测试现状报告", "report_period": "2026-12",
               "path": "reports/test.md", "sha256": "a" * 64, "section": "现状结论",
               "excerpt": "女频样本中清醒女主、职业错位和强关系钩子出现于新书高位；单期现状，不能当涨跌结论。",
               "excerpt_truncated": False, "usage": "仅参考"}
        draft = self.service.generate(self.book["id"], idea="女主职业重建", request_id="with-market", market_intel_ref=ref)
        self.assertEqual(draft["market_intel_ref"]["sha256"], "a" * 64)
        self.assertEqual(self.generator.calls[-1]["market_reference"]["title"], "测试现状报告")
        answered = self.service.answer(draft["id"], answers=[{"question_id": "pov", "answer": "第一人称"}], request_id="market-answer")
        self.assertEqual(answered["market_intel_ref"]["title"], "测试现状报告")
        confirmed = self.service.confirm(answered["id"], request_id="market-confirm", accept_recommended=True)
        self.assertEqual(confirmed["market_intel_ref"]["sha256"], "a" * 64)
        revised = self.service.revise(self.book["id"], instruction="更贴近职业错位而非霸总", request_id="market-revise")
        self.assertEqual(revised["market_intel_ref"]["title"], "测试现状报告")
        self.assertEqual(self.generator.calls[-1]["market_reference"]["title"], "测试现状报告")
        generator = CodexProposalGenerator(artifact_root=self.base / "prompt-only")
        with_market = generator.build_prompt("写职场", [], market_reference=ref)
        self.assertIn("本次提供的现状分析摘录来自项目已保存的本机报告", with_market)
        self.assertIn("明确说明采用了哪条有来源的现状信号", with_market)
        self.assertIn(ref["excerpt"], with_market)
        self.assertNotIn("本次未提供市场现状参考", with_market)
        without_market = generator.build_prompt("写职场", [])
        self.assertIn("本次未提供市场现状参考", without_market)
        self.assertNotIn(ref["excerpt"], without_market)

    def test_empty_idea_prompt_uses_placeholder_and_keeps_schema_constraints(self):
        generator = CodexProposalGenerator(artifact_root=self.base / "empty-idea-prompt")
        prompt = generator.build_prompt("", [])
        self.assertIn(EMPTY_IDEA_PLACEHOLDER, prompt)
        self.assertIn("## 作者原始想法", prompt)
        self.assertIn("输出必须严格符合给定 JSON Schema", prompt)
        self.assertIn("至少给出 1–3 个可比较方向", prompt)
        self.assertIn("本次未提供市场现状参考", prompt)
        non_empty = generator.build_prompt("写职场", [])
        self.assertIn("写职场", non_empty)
        self.assertNotIn(EMPTY_IDEA_PLACEHOLDER, non_empty)

    def test_field_edits_carry_current_setting_and_instruction_into_revision_prompt(self):
        first = self.service.generate(self.book["id"], idea="写校园故事", request_id="fields-base")
        old = first["payload"]["draft"]["protagonist"]
        edits = [{"field": "protagonist", "label": "主角", "current_value": old, "instruction": "改成有十年经验的职校女教师"}]
        revised = self.service.revise(self.book["id"], instruction="", request_id="fields-revise", field_edits=edits)
        self.assertEqual(self.generator.calls[-1]["field_edits"][0]["instruction"], edits[0]["instruction"])
        self.assertEqual(revised["payload"]["revision_history"][-1]["field_edits"][0]["label"], "主角")
        prompt = CodexProposalGenerator(artifact_root=self.base / "field-prompt").build_prompt(
            "写校园故事", [], previous_draft=first["payload"]["draft"], field_edits=edits
        )
        self.assertIn("作者在各设定旁写下的定向修改", prompt)
        self.assertIn(f"当前内容：{old}", prompt)
        self.assertIn("作者要求：改成有十年经验的职校女教师", prompt)


if __name__ == "__main__":
    unittest.main()
