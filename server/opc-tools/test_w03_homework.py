#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Comprehensive unit & HTTP integration tests for W03 Station 3 homework system.

Pure stdlib + Mock Feishu client (ZERO writes to real Feishu!).
"""

import ast
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_TEST_TMP = tempfile.mkdtemp(prefix="w03_test_env_")
os.environ["OPC_DATA_DIR"] = os.path.join(_TEST_TMP, "opc_data")
os.environ["W02_DATA_DIR"] = os.path.join(_TEST_TMP, "w02_data")
os.environ["W03_DATA_DIR"] = os.path.join(_TEST_TMP, "w03_data")
os.environ["W02_AUTH_MODE"] = "device"
os.environ["OPC_FALLBACK_CLOSED_LOOP_ENV"] = "0"
os.environ["OPC_ACCESS_CODE"] = "opc_test_code"

_OPC_TOOLS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _OPC_TOOLS_DIR.parents[1]
if str(_OPC_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_OPC_TOOLS_DIR))

import db  # noqa: E402
import server  # noqa: E402
from w02 import auth as w02_auth  # noqa: E402
from w02 import feishu_api  # noqa: E402
from w03 import feishu_sync  # noqa: E402
from w03 import service as w03_service  # noqa: E402
from w03 import stage_config as w03_stage_config  # noqa: E402

SAMPLE_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
SAMPLE_MD_NODE1 = (
    "# W03-1 用户模型与需求假设报告\n\n"
    "这是节点 1 的完整用户模型分析报告，详细拆解了 5 层用户心智状态、"
    "从 -1 到 100 的行为路径以及待真人访谈验证的核心纯需求假设。\n" * 3
)
SAMPLE_MD_NODE2 = (
    "# W03-2 找种子用户渠道与访谈计划\n\n"
    "这是节点 2 的渠道与访谈计划报告，明确优先触达的 2 个高密度种子用户渠道、"
    "冷启动破冰话术、核心访谈问题提纲以及推进节奏。\n" * 3
)
SAMPLE_MD_NODE3 = (
    "# W03-3 用户需求推演报告终稿\n\n"
    "这是节点 3 的最终需求推演报告，基于多场真实用户访谈一手反馈，"
    "完整校准了用户痛点、决策触发场景、核心风险解除路径以及下一阶段试水动作。\n" * 5
)
SAMPLE_SUM_NODE1 = "我的目标用户是年营收500万以下外贸工厂老板，他们目前处于心智3-4层，核心卡点是老客户复购跟进全靠微信手动记，下一步约访5位厂长验证真卡点。"
SAMPLE_SUM_NODE2 = "本周先从垂直外贸老板微信社群与老同事转介绍2个渠道约访8位中小厂长，今晚发完前5条私信破冰消息。"
SAMPLE_SUM_NODE3 = "① 需求假设验证：实访6位厂长后确认报价跟进漏单为高频刚需；② 核心风险解除：验证老板愿意直接发微信聊天记录整理；③ 瞄准场景与用户：聚焦10人以内外贸工贸一体老板；④ 本次调研档位：已锁定2位共创客户约好下周试跑。"


class MockW03FeishuClient(object):
    """In-memory mock for Feishu Bitable + Drive Media (ZERO network calls)."""

    def __init__(self):
        self.lock = threading.RLock()
        self.master_records = {
            "mrec_alice": {
                "record_id": "mrec_alice",
                "fields": {
                    "微信名（群昵称）": "测试甲",
                    "W03 找需求": "未交",
                    "fldPuIdShn": "未交",
                    "W01 找方向": "达标(已发证)",
                    "W02 做预判": "达标(已发证)",
                },
            },
            "mrec_bob": {
                "record_id": "mrec_bob",
                "fields": {
                    "微信名（群昵称）": "测试乙",
                    "W03 找需求": "未交",
                    "fldPuIdShn": "未交",
                },
            },
        }
        self.detail_records = {}
        self.media_store = {}
        self.upload_calls = []
        self.master_put_calls = []
        self.detail_post_calls = []
        self.tracking_write_calls = []
        self.search_bodies = []
        self.fail_next_reads = 0
        self.always_fail_reads = False
        self._seq = 0

    def is_configured(self):
        return True

    def upload_media(self, parent_type, parent_node, file_name, file_bytes, content_type="application/octet-stream", timeout=60):
        with self.lock:
            self._seq += 1
            tok = "ftok_%d_%s" % (self._seq, hashlib.md5(file_bytes).hexdigest()[:8])
            self.media_store[tok] = {"name": file_name, "bytes": file_bytes, "content_type": content_type}
            self.upload_calls.append({"parent_type": parent_type, "parent_node": parent_node, "file_name": file_name, "token": tok})
            return tok

    def download_media(self, file_token, attempts=3, timeout=60):
        with self.lock:
            if file_token not in self.media_store:
                raise RuntimeError("media_not_found")
            return self.media_store[file_token]["bytes"]

    def req(self, method, path, body=None, retry=True, timeout=30):
        with self.lock:
            schema = w03_stage_config.load_schema_config()
            master_tid = schema["master_table_id"]
            detail_tid = schema["detail_table_id"] or "tbl_mock_w03_detail"

            # Guard: NEVER write to tracking table tbl7e2OzKaxug2dw
            if "tbl7e2OzKaxug2dw" in path and method in ("POST", "PUT", "PATCH", "DELETE"):
                self.tracking_write_calls.append((method, path, body))
                return 403, {"code": 999999, "msg": "FORBIDDEN_TRACKING_WRITE"}

            # Simulate transient 1254607 Data not ready
            if "/records/search" in path:
                if self.always_fail_reads:
                    return 200, {"code": 1254607, "msg": "Data not ready"}
                if self.fail_next_reads > 0:
                    self.fail_next_reads -= 1
                    return 200, {"code": 1254607, "msg": "Data not ready"}

            # List tables fallback
            if method == "GET" and "/tables?" in path:
                return 200, {"code": 0, "data": {"items": [{"table_id": detail_tid, "name": "第3关找需求作业提交明细表"}], "has_more": False}}

            # Master table search
            if method == "POST" and ("/tables/%s/records/search" % master_tid) in path:
                self.search_bodies.append({"table": "master", "body": body})
                filt = (body or {}).get("filter") or {}
                want_name = None
                for cond in filt.get("conditions") or []:
                    if cond.get("field_name") == "微信名（群昵称）" and cond.get("value"):
                        want_name = cond["value"][0]
                fnames = (body or {}).get("field_names") or []
                items = []
                for rec in self.master_records.values():
                    if want_name and rec["fields"].get("微信名（群昵称）") != want_name:
                        continue
                    if fnames:
                        proj = {k: v for k, v in rec["fields"].items() if k in fnames}
                    else:
                        proj = dict(rec["fields"])
                    items.append({"record_id": rec["record_id"], "fields": proj})
                return 200, {"code": 0, "data": {"items": items, "has_more": False}}

            # Master table PUT update
            if method == "PUT" and ("/tables/%s/records/" % master_tid) in path:
                rid = path.rsplit("/records/", 1)[1].split("?")[0]
                fields = dict((body or {}).get("fields") or {})
                self.master_put_calls.append({"record_id": rid, "fields": fields})
                if rid not in self.master_records:
                    return 404, {"code": 1254043, "msg": "RecordIdNotFound"}
                self.master_records[rid]["fields"].update(fields)
                return 200, {"code": 0, "data": {"record": self.master_records[rid]}}

            # Detail table search
            if method == "POST" and ("/tables/%s/records/search" % detail_tid) in path:
                self.search_bodies.append({"table": "detail", "body": body})
                filt = (body or {}).get("filter") or {}
                want_name = None
                for cond in filt.get("conditions") or []:
                    if cond.get("field_name") == "微信名（群昵称）" and cond.get("value"):
                        want_name = cond["value"][0]
                items = []
                for rec in self.detail_records.values():
                    if want_name and rec["fields"].get("微信名（群昵称）") != want_name:
                        continue
                    items.append({"record_id": rec["record_id"], "fields": dict(rec["fields"])})
                return 200, {"code": 0, "data": {"items": items, "has_more": False}}

            # Detail table POST create
            if method == "POST" and ("/tables/%s/records" % detail_tid) in path and "/search" not in path:
                self._seq += 1
                rid = "drec_%d" % self._seq
                fields = dict((body or {}).get("fields") or {})
                self.detail_post_calls.append({"record_id": rid, "fields": fields})
                self.detail_records[rid] = {"record_id": rid, "fields": fields}
                return 200, {"code": 0, "data": {"record": self.detail_records[rid]}}

            # Detail table PUT update (mark old version not latest)
            if method == "PUT" and ("/tables/%s/records/" % detail_tid) in path:
                rid = path.rsplit("/records/", 1)[1].split("?")[0]
                fields = dict((body or {}).get("fields") or {})
                if rid in self.detail_records:
                    self.detail_records[rid]["fields"].update(fields)
                return 200, {"code": 0, "data": {"record": self.detail_records.get(rid, {"record_id": rid})}}

            return 404, {"code": 404, "msg": "mock_unhandled: %s %s" % (method, path)}


def _http_req(base_url, method, path, body=None, headers=None, cookie=""):
    hdrs = dict(headers or {})
    if cookie:
        hdrs["Cookie"] = cookie
    req = urllib.request.Request(base_url + path, data=body, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read()
            return resp.status, dict(resp.headers), raw
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, dict(e.headers), raw


def _extract_cookie(headers):
    for k, v in headers.items():
        if k.lower() == "set-cookie" and "w02_sid=" in v:
            return v.split(";", 1)[0].strip()
    return ""


class W03StaticAndSecurityTests(unittest.TestCase):
    def test_four_official_assets_sha256_and_no_skill4(self):
        files_dir = Path(w03_stage_config.get_files_dir())
        self.assertTrue(files_dir.is_dir(), "w03_assets/files directory must exist")
        actual_names = sorted(p.name for p in files_dir.iterdir() if p.is_file())
        self.assertEqual(len(actual_names), 4, "Exactly 4 official W03 files allowed")
        for nm in actual_names:
            self.assertNotIn("Skill4", nm)
            self.assertNotIn("skill4", nm.lower())

        for key, spec in w03_stage_config.OFFICIAL_ASSETS.items():
            fpath, resolved, err = w03_stage_config.resolve_asset(key)
            self.assertIsNone(err, "resolve_asset(%s) failed: %s" % (key, err))
            self.assertEqual(os.path.getsize(fpath), spec["expected_size"], "size mismatch for %s" % key)
            self.assertEqual(w03_stage_config.compute_file_sha256(fpath), spec["expected_sha256"], "sha256 mismatch for %s" % key)

        fpath4, spec4, err4 = w03_stage_config.resolve_asset("skill4")
        self.assertIsNone(fpath4)
        self.assertEqual(err4, "not_found")

    def test_python36_ast_compatibility_all_backend_files(self):
        py_files = list(_OPC_TOOLS_DIR.glob("*.py")) + list((_OPC_TOOLS_DIR / "w02").glob("*.py")) + list((_OPC_TOOLS_DIR / "w03").glob("*.py"))
        self.assertGreater(len(py_files), 10)
        for p in py_files:
            src = p.read_text(encoding="utf-8")
            try:
                ast.parse(src, filename=str(p), feature_version=(3, 6))
            except SyntaxError as exc:
                self.fail("Python 3.6 syntax error in %s: %s" % (p, exc))

    def test_p0_runtime_guards_reject_forbidden_fields_and_auto_cert(self):
        for bad_key in ("fldPuIdShn", "W03 找需求", "fldahRzpHu", "W01 找方向", "fldgE56icI", "W02 做预判", "W02-额外加次", "随机非法列"):
            with self.assertRaises(RuntimeError) as ctx:
                feishu_sync.assert_safe_master_payload({bad_key: "已提交"})
            self.assertIn("P0_GUARD", str(ctx.exception))

        with self.assertRaises(RuntimeError) as ctx2:
            feishu_sync.assert_safe_detail_payload(3, {"审核状态": "已通过发证"})
        self.assertIn("P0_GUARD", str(ctx2.exception))

        with self.assertRaises(RuntimeError) as ctx3:
            feishu_sync.assert_safe_detail_payload(3, {"审核状态": "自动解锁小作业"})
        self.assertIn("P0_GUARD", str(ctx3.exception))

        # Allowed payloads pass cleanly
        feishu_sync.assert_safe_master_payload({"W03-3 需求推演终稿": "已提交", "W03-调研档位": "锁定共创"})
        feishu_sync.assert_safe_detail_payload(3, {"审核状态": "待老师审阅"})

    def test_frontend_html_compliance_and_copy_audit(self):
        html_path = _REPO_ROOT / "opc" / "w03" / "index.html"
        self.assertTrue(html_path.is_file())
        html = html_path.read_text(encoding="utf-8")

        self.assertIn('content="noindex, nofollow"', html)
        self.assertNotIn("fonts.googleapis.com", html)
        # Zero banned words (incl. removed Node 1 PNG image artifacts & 找法层 typo)
        for banned in (
            "陪跑",
            "Skill 4",
            "Skill4",
            "skill4",
            "证书已发放",
            "下载证书",
            "已自动通关",
            "高清用户模型图",
            "高清用户模型 .png",
            "没看到高清 .png",
            "选择用户模型图文件",
            "node1ImageBlock",
            "找法层",
        ):
            self.assertNotIn(banned, html, "Banned word found in opc/w03/index.html: %s" % banned)
        # Backend stage_config Node 1 copy must also have zero residual 用户模型图 / 找法层
        stage1_cfg = w03_stage_config.STAGES_SPEC["1"]
        for field_k in ("subtitle", "step_guide", "group_check_label"):
            self.assertNotIn("用户模型图", stage1_cfg[field_k], "Residual 用户模型图 in stage_config stage 1 %s" % field_k)
        self.assertNotIn("找法层", json.dumps(w03_stage_config.STAGES_SPEC, ensure_ascii=False))
        # Required P0 warm manual review copy
        self.assertIn("第 3 关通关大作业已提交成功！老师将逐份人工审阅后为你亲自颁发第 3 关【探需者】证书", html)
        # Required 3-step onboarding verified URLs & prompt
        self.assertIn("https://www.doubao.com/download/desktop", html)
        self.assertIn("https://www.workbuddy.cn/", html)
        self.assertIn("请学习这个技能", html)
        # Required sticky 3-node wizard, helper drawers, Node-2-only weapon library & Node 3 verbatim examples
        self.assertIn("position: sticky;", html)
        self.assertIn("第 1 步｜画清用户模型", html)
        self.assertIn("第 2 步｜渠道与访谈计划", html)
        self.assertIn("第 3 步｜需求推演终稿", html)
        self.assertIn("推荐 AI 工具清单（支持拖入 .zip 技能包）", html)
        self.assertIn("常见小问题 10 秒排障（5 问速查）", html)
        self.assertIn("const weaponDrawerHtml = nodeNum === 2", html)
        self.assertIn("https://scn56ft587i4.feishu.cn/wiki/FDVOwXlHpiFLfgkThcec6pi7n7d", html)
        # Node 3 dual-path order: Path A (AI first, recommended) BEFORE Path B (manual fill, optional)
        idx_path_a = html.find("路径 A：先让 AI 按模板写初稿，自己理解再手改一遍")
        idx_path_b = html.find("路径 B：直接亲手对照填写")
        self.assertGreater(idx_path_a, 0, "Missing Node 3 Path A AI-first copy")
        self.assertGreater(idx_path_b, 0, "Missing Node 3 Path B manual-fill copy")
        self.assertLess(idx_path_a, idx_path_b, "Node 3 Path A must appear before Path B")
        self.assertIn("先让 AI 按模板写初稿，自己理解再手改一遍 <span class=\"path-badge\">推荐</span>", html)
        self.assertIn("直接亲手对照填写 <span class=\"path-badge optional\">可选</span>", html)
        self.assertIn("我的第 3 关作业提交汇总", html)
        self.assertIn("填写示例（照着填 1 分钟搞定）", html)
        self.assertIn("报告末尾已自动帮你写好可直接复制的一句话，直接发大群并贴到下面提交即可解锁", html)
        self.assertIn("出一份单场访谈报告攒下来", html)
        self.assertIn("等到你觉得手头反馈够清晰、可以完成需求推演的时候，就开始把这些访谈过的用户报告信息", html)
        self.assertIsNone(re.search(r"w03\s*页面?", html, re.I), "Bare 'w03 页' / 'w03 页面' found in opc/w03/index.html")
        self.assertIsNone(
            re.search(r"w03\s*页面?", json.dumps(w03_stage_config.STAGES_SPEC, ensure_ascii=False), re.I),
            "Bare 'w03 页' / 'w03 页面' found in stage_config.py",
        )
        self.assertIn('<div class="example-line', html)
        for line in (
            "【第3关交作业｜山间民宿淡季短片】",
            "① 需求假设验证：排掉了自养团队大店，摸清独立山间民宿主不指望爆款，只求淡季主页活着体面、不再忙到断更，已有两位老板主动要看样片和约试拍；",
            "② 核心风险解除：已确认老板愿为省心买单，最后只需顺手确认前台能否配合发素材和想要的画风；",
            "③ 瞄准用户与场景：瞄准忙店务、怕淡季主页停更的独立山间民宿主，先做轻省短片切口（只承诺约定步骤和内容，结果取决于双方配合与条件）；",
            "④ 本次调研档位：处于「继续深入沟通推进试水」档，这周发样片推进试拍。",
            "【第3关交作业｜硬件产品经理立项模拟追问】",
            "① 需求假设验证：聊完几位在职同行，验证了「立项上会前两周最怕被老板当场问穿返工」是硬刚需，排掉了只想听泛理论课的新手；",
            "② 核心风险解除：用脱敏框架提前解掉了大家最担心的公司资料泄密顾虑，也确认单次60分钟拆解就能接住；",
            "③ 瞄准用户与场景：瞄准临上会救急的中小厂硬件产品经理，先做单次立项模拟追问与提纲排查（只承诺约定步骤和内容，结果取决于双方配合与条件）；",
            "④ 本次调研档位：已做到「拿到预付费」档，实收2笔可退试水款，另锁定1位周末共创试跑！",
        ):
            self.assertIn(line, html, "Missing verbatim Node 3 example line: %s" % line)
        # Zero internal version number noise (e.g. V1.0 / v2 / V3.2)
        self.assertIsNone(re.search(r"(?<![A-Za-z0-9])[vV]\d+(?:\.\d+)*\b", html), "Version number noise found in opc/w03/index.html")


class W03HttpIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        cls.srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.OpcToolsHandler)
        cls.port = cls.srv.server_address[1]
        cls.base = "http://127.0.0.1:%d" % cls.port
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        shutil.rmtree(_TEST_TMP, ignore_errors=True)

    def setUp(self):
        # Clean isolated data directories per test
        for d in (os.environ["W02_DATA_DIR"], os.environ["W03_DATA_DIR"]):
            if os.path.isdir(d):
                shutil.rmtree(d)
            os.makedirs(d, exist_ok=True)
        w02_auth.reset_secret_cache()
        self.mock = MockW03FeishuClient()
        w03_service.set_client(self.mock)
        # Speed up retry delays in unit tests
        self._orig_delays = feishu_sync.RETRY_DELAYS
        feishu_sync.RETRY_DELAYS = (0.01, 0.01, 0.01)

    def tearDown(self):
        feishu_sync.RETRY_DELAYS = self._orig_delays
        w03_service.set_client(None)

    def _bind_alice(self):
        st, hdrs, raw = _http_req(
            self.base,
            "POST",
            "/opc/api/w03/bind",
            body=json.dumps({"name": "测试甲"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200, raw.decode("utf-8", "replace"))
        cookie = _extract_cookie(hdrs)
        self.assertTrue(cookie.startswith("w02_sid="))
        return cookie, json.loads(raw.decode("utf-8"))

    def test_full_e2e_lifecycle_unlocks_versions_and_p0_guards(self):
        # 1. Free top download of skill1 (NO cookie, NO login!)
        st, hdrs, raw = _http_req(self.base, "GET", "/opc/api/w03/asset?key=skill1")
        self.assertEqual(st, 200)
        self.assertEqual(len(raw), 33771)
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(),
            "696226afca11481f80f5958afe17f7d3a8528dcbc12b574a63dfb83e56cc5260",
        )
        self.assertEqual(hashlib.sha256(raw).hexdigest(), w03_stage_config.OFFICIAL_ASSETS["skill1"]["expected_sha256"])
        self.assertIn("noindex, nofollow", hdrs.get("X-Robots-Tag", ""))

        # 2. Locked assets return 403; skill4 returns 404
        for locked_path in (
            "/opc/api/w03/asset?key=skill2",
            "/opc/api/w03/asset?key=skill3",
            "/opc/api/w03/asset?key=template",
            "/opc/api/w03/template-text",
        ):
            st_l, _, _ = _http_req(self.base, "GET", locked_path)
            self.assertEqual(st_l, 403, "Expected 403 for %s" % locked_path)

        st_4, _, _ = _http_req(self.base, "GET", "/opc/api/w03/asset?key=skill4")
        self.assertEqual(st_4, 404)

        # 3. Names list uses field_names projection
        st_n, _, raw_n = _http_req(self.base, "GET", "/opc/api/w03/names")
        self.assertEqual(st_n, 200)
        self.assertEqual(json.loads(raw_n.decode("utf-8"))["names"], ["测试乙", "测试甲"])
        self.assertEqual(self.mock.search_bodies[-1]["body"]["field_names"], ["微信名（群昵称）"])

        # 4. Bind Alice (and verify /w02/me shares same cookie!)
        cookie, bind_data = self._bind_alice()
        self.assertEqual(bind_data["status"]["unlockedMax"], 1)

        # Even after binding, skill2/3/template must STILL be 403 before node 1 submit!
        st_s2_locked, _, _ = _http_req(self.base, "GET", "/opc/api/w03/asset?key=skill2", cookie=cookie)
        self.assertEqual(st_s2_locked, 403)

        # Trying to skip ahead to Node 2 must return 403
        body_skip, ct_skip = feishu_api.build_multipart(
            {"node": "2", "summary": SAMPLE_SUM_NODE2, "md_text": SAMPLE_MD_NODE2},
            {},
        )
        st_skip, _, _ = _http_req(self.base, "POST", "/opc/api/w03/submit", body=body_skip, headers={"Content-Type": ct_skip}, cookie=cookie)
        self.assertEqual(st_skip, 403)

        # 5. Node 1 submit: upload .md file + PNG image
        uploads_before = len(self.mock.upload_calls)
        body1, ct1 = feishu_api.build_multipart(
            {"node": "1", "summary": SAMPLE_SUM_NODE1, "posted_in_group": "true"},
            {
                "md_file": ("node1_model.md", SAMPLE_MD_NODE1.encode("utf-8"), "text/markdown"),
                "image_file": ("model_diagram.png", SAMPLE_PNG, "image/png"),
            },
        )
        st1, _, raw1 = _http_req(self.base, "POST", "/opc/api/w03/submit", body=body1, headers={"Content-Type": ct1}, cookie=cookie)
        self.assertEqual(st1, 200, raw1.decode("utf-8", "replace"))
        r1 = json.loads(raw1.decode("utf-8"))
        self.assertEqual(r1["unlockedMax"], 2)
        self.assertEqual(r1["version"], 1)
        self.assertTrue(r1["feishu_sync"]["master_w03_main_untouched"])

        # Assert single upload per media reused in BOTH tables
        self.assertEqual(len(self.mock.upload_calls) - uploads_before, 2)
        det1 = self.mock.detail_post_calls[-1]["fields"]
        mas1 = self.mock.master_put_calls[-1]["fields"]
        self.assertEqual(det1["完整报告md"], mas1["W03-1-完整报告md"])
        self.assertEqual(det1["用户模型图"], mas1["W03-1-用户模型图"])
        self.assertEqual(det1["审核状态"], "自动解锁小作业")
        self.assertEqual(mas1["W03-1 用户模型"], "已提交")
        self.assertNotIn("fldPuIdShn", mas1)
        self.assertNotIn("W03 找需求", mas1)
        img_token_v1 = mas1["W03-1-用户模型图"]

        # Skill 2 now unlocked (200 + exact SHA-256); Skill 3 still 403
        st_s2, _, raw_s2 = _http_req(self.base, "GET", "/opc/api/w03/asset?key=skill2", cookie=cookie)
        self.assertEqual(st_s2, 200)
        self.assertEqual(len(raw_s2), 46461)
        self.assertEqual(
            hashlib.sha256(raw_s2).hexdigest(),
            "f50a7157448f1d26f620984e60251839a362872005b0d5c36a4e6c786462351e",
        )
        self.assertEqual(hashlib.sha256(raw_s2).hexdigest(), w03_stage_config.OFFICIAL_ASSETS["skill2"]["expected_sha256"])
        st_s3_locked, _, _ = _http_req(self.base, "GET", "/opc/api/w03/asset?key=skill3", cookie=cookie)
        self.assertEqual(st_s3_locked, 403)

        # 6. Node 1 re-submit via pasted md_text WITHOUT image -> preserves existing master image!
        body1_v2, ct1_v2 = feishu_api.build_multipart(
            {"node": "1", "summary": SAMPLE_SUM_NODE1 + "（第2版微调）", "md_text": SAMPLE_MD_NODE1 + "\n补充迭代说明。", "posted_in_group": "false"},
            {},
        )
        st1_v2, _, raw1_v2 = _http_req(self.base, "POST", "/opc/api/w03/submit", body=body1_v2, headers={"Content-Type": ct1_v2}, cookie=cookie)
        self.assertEqual(st1_v2, 200, raw1_v2.decode("utf-8", "replace"))
        r1_v2 = json.loads(raw1_v2.decode("utf-8"))
        self.assertEqual(r1_v2["version"], 2)
        mas1_v2_put = self.mock.master_put_calls[-1]["fields"]
        self.assertNotIn("W03-1-用户模型图", mas1_v2_put, "Re-submit without image must NOT overwrite/clear master image")
        self.assertEqual(self.mock.master_records["mrec_alice"]["fields"]["W03-1-用户模型图"], img_token_v1)
        # Detail table preserved v1 (is_latest=False) and appended v2 (is_latest=True)
        n1_rows = [r["fields"] for r in self.mock.detail_records.values() if r["fields"]["提交节点"] == "W03-1 用户模型"]
        self.assertEqual(len(n1_rows), 2)
        v1_row = next(r for r in n1_rows if r["提交版次"] == 1)
        v2_row = next(r for r in n1_rows if r["提交版次"] == 2)
        self.assertFalse(v1_row["是否最新版本"])
        self.assertTrue(v2_row["是否最新版本"])

        # 7. Node 2 submit -> unlocks Skill 3 + Template at once!
        body2, ct2 = feishu_api.build_multipart(
            {"node": "2", "summary": SAMPLE_SUM_NODE2, "md_text": SAMPLE_MD_NODE2, "posted_in_group": "true"},
            {},
        )
        st2, _, raw2 = _http_req(self.base, "POST", "/opc/api/w03/submit", body=body2, headers={"Content-Type": ct2}, cookie=cookie)
        self.assertEqual(st2, 200, raw2.decode("utf-8", "replace"))
        r2 = json.loads(raw2.decode("utf-8"))
        self.assertEqual(r2["unlockedMax"], 3)
        self.assertEqual([a["key"] for a in r2["newly_unlocked_assets"]], ["skill3", "template"])
        self.assertGreater(len(r2["template_markdown"]), 1000)

        st_s3, _, raw_s3 = _http_req(self.base, "GET", "/opc/api/w03/asset?key=skill3", cookie=cookie)
        self.assertEqual(st_s3, 200)
        self.assertEqual(len(raw_s3), 56141)
        self.assertEqual(hashlib.sha256(raw_s3).hexdigest(), w03_stage_config.OFFICIAL_ASSETS["skill3"]["expected_sha256"])

        st_tpl, _, raw_tpl = _http_req(self.base, "GET", "/opc/api/w03/asset?key=template", cookie=cookie)
        self.assertEqual(st_tpl, 200)
        self.assertEqual(len(raw_tpl), 15606)
        self.assertEqual(
            hashlib.sha256(raw_tpl).hexdigest(),
            "7bd7bdd71c12516dc46a5594794c61b38188943f6bb31efcd25a93aebcaf1d29",
        )
        self.assertEqual(hashlib.sha256(raw_tpl).hexdigest(), w03_stage_config.OFFICIAL_ASSETS["template"]["expected_sha256"])

        st_tt, _, raw_tt = _http_req(self.base, "GET", "/opc/api/w03/template-text", cookie=cookie)
        self.assertEqual(st_tt, 200)
        tt = json.loads(raw_tt.decode("utf-8"))
        self.assertEqual(tt["size_bytes"], 15606)
        self.assertEqual(tt["sha256"], "7bd7bdd71c12516dc46a5594794c61b38188943f6bb31efcd25a93aebcaf1d29")
        self.assertEqual(tt["sha256"], w03_stage_config.OFFICIAL_ASSETS["template"]["expected_sha256"])
        self.assertEqual(tt["content"].encode("utf-8"), raw_tpl)

        # 8. Node 3 submit: invalid/missing survey_tier returns 400
        for bad_tier in ("", "随便瞎填", "已发证"):
            body3_bad, ct3_bad = feishu_api.build_multipart(
                {"node": "3", "summary": SAMPLE_SUM_NODE3, "md_text": SAMPLE_MD_NODE3, "survey_tier": bad_tier},
                {},
            )
            st3_bad, _, _ = _http_req(self.base, "POST", "/opc/api/w03/submit", body=body3_bad, headers={"Content-Type": ct3_bad}, cookie=cookie)
            self.assertEqual(st3_bad, 400, "Expected 400 for invalid survey_tier=%r" % (bad_tier,))

        # 9. Node 3 valid submit (v1: 锁定共创) & P0 assertions
        body3, ct3 = feishu_api.build_multipart(
            {"node": "3", "summary": SAMPLE_SUM_NODE3, "md_text": SAMPLE_MD_NODE3, "survey_tier": "锁定共创", "posted_in_group": "true"},
            {},
        )
        st3, _, raw3 = _http_req(self.base, "POST", "/opc/api/w03/submit", body=body3, headers={"Content-Type": ct3}, cookie=cookie)
        self.assertEqual(st3, 200, raw3.decode("utf-8", "replace"))
        r3 = json.loads(raw3.decode("utf-8"))
        self.assertEqual(r3["version"], 1)
        self.assertEqual(r3["review_status"], "待老师审阅")
        self.assertEqual(r3["message"], "第 3 关通关大作业已提交成功！老师将逐份人工审阅后为你亲自颁发第 3 关【探需者】证书")
        det3 = self.mock.detail_post_calls[-1]["fields"]
        self.assertEqual(det3["审核状态"], "待老师审阅")
        self.assertEqual(det3["调研档位"], "锁定共创")
        self.assertEqual(self.mock.master_records["mrec_alice"]["fields"]["W03-3 需求推演终稿"], "已提交")
        self.assertEqual(self.mock.master_records["mrec_alice"]["fields"]["W03-调研档位"], "锁定共创")
        # P0 Ultimate Check: fldPuIdShn / W03 找需求 COMPLETELY UNTOUCHED!
        self.assertEqual(self.mock.master_records["mrec_alice"]["fields"]["W03 找需求"], "未交")
        self.assertEqual(self.mock.master_records["mrec_alice"]["fields"]["fldPuIdShn"], "未交")
        self.assertEqual(len(self.mock.tracking_write_calls), 0)

        # 10. Node 3 re-submit (v2: 拿到预付费) -> keeps v1 (False), appends v2 (True), updates master
        body3_v2, ct3_v2 = feishu_api.build_multipart(
            {"node": "3", "summary": SAMPLE_SUM_NODE3 + "（已拿到首笔预付费）", "md_text": SAMPLE_MD_NODE3 + "\n预付费收款记录。", "survey_tier": "拿到预付费", "posted_in_group": "true"},
            {},
        )
        st3_v2, _, raw3_v2 = _http_req(self.base, "POST", "/opc/api/w03/submit", body=body3_v2, headers={"Content-Type": ct3_v2}, cookie=cookie)
        self.assertEqual(st3_v2, 200)
        r3_v2 = json.loads(raw3_v2.decode("utf-8"))
        self.assertEqual(r3_v2["version"], 2)
        n3_rows = [r["fields"] for r in self.mock.detail_records.values() if r["fields"]["提交节点"] == "W03-3 需求推演终稿"]
        self.assertEqual(len(n3_rows), 2)
        self.assertFalse(next(r for r in n3_rows if r["提交版次"] == 1)["是否最新版本"])
        self.assertTrue(next(r for r in n3_rows if r["提交版次"] == 2)["是否最新版本"])
        self.assertEqual(self.mock.master_records["mrec_alice"]["fields"]["W03-调研档位"], "拿到预付费")
        self.assertEqual(self.mock.master_records["mrec_alice"]["fields"]["W03 找需求"], "未交")

        # 11. Transient 1254607 retry & degraded fallback preserving unlockedMax==3
        w03_service.invalidate_status_cache("测试甲")
        self.mock.fail_next_reads = 2
        st_retry, _, raw_retry = _http_req(self.base, "GET", "/opc/api/w03/status?refresh=1", cookie=cookie)
        self.assertEqual(st_retry, 200)
        self.assertEqual(json.loads(raw_retry.decode("utf-8"))["unlockedMax"], 3)

        # Total Feishu read outage -> local store fallback preserves unlockedMax==3
        w03_service.invalidate_status_cache("测试甲")
        self.mock.always_fail_reads = True
        st_deg, _, raw_deg = _http_req(self.base, "GET", "/opc/api/w03/status?refresh=1", cookie=cookie)
        self.assertEqual(st_deg, 200)
        deg_data = json.loads(raw_deg.decode("utf-8"))
        self.assertEqual(deg_data["unlockedMax"], 3)
        self.assertTrue(deg_data["degraded"])

        # Assert NO master PUT ever touched any forbidden column across the entire test run
        for call in self.mock.master_put_calls:
            for k in call["fields"].keys():
                self.assertNotIn(k, feishu_sync.FORBIDDEN_MASTER_FIELD_IDS)
                self.assertNotIn(k, feishu_sync.FORBIDDEN_MASTER_FIELD_NAMES)
                self.assertIn(k, feishu_sync.ALLOWED_MASTER_W03_FIELD_NAMES)


if __name__ == "__main__":
    unittest.main(verbosity=2)
