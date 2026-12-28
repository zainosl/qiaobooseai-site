#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Comprehensive unit & HTTP integration tests for W02 Station 2 homework system.

Pure stdlib + Mock Feishu client (ZERO writes to real Feishu!).
"""

import ast
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

# Isolate data directory before importing server/config
_TEST_TMP = tempfile.mkdtemp(prefix="w02_test_env_")
os.environ["OPC_DATA_DIR"] = os.path.join(_TEST_TMP, "opc_data")
os.environ["W02_DATA_DIR"] = os.path.join(_TEST_TMP, "w02_data")
os.environ["W02_AUTH_MODE"] = "device"
os.environ["OPC_FALLBACK_CLOSED_LOOP_ENV"] = "0"
os.environ["OPC_ACCESS_CODE"] = "opc_test_code"

import sys

_OPC_TOOLS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _OPC_TOOLS_DIR.parents[1]
if str(_OPC_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_OPC_TOOLS_DIR))

import config  # noqa: E402
import db  # noqa: E402
import server  # noqa: E402
from w02 import auth as w02_auth  # noqa: E402
from w02 import feishu_api  # noqa: E402
from w02 import router as w02_router  # noqa: E402
from w02 import service as w02_service  # noqa: E402
from w02 import stage_config  # noqa: E402
from w02 import unbind as w02_unbind  # noqa: E402

SAMPLE_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
SAMPLE_JPG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
SAMPLE_WEBP = b"RIFF\x18\x00\x00\x00WEBP" + b"\x00" * 16
SAMPLE_MD = "# 第 2 站完整分析报告\n\n这是完整报告正文，包含详细推演与五步法拆解。\n".encode("utf-8")
SAMPLE_SUMMARY = (
    "我原先想做面向大众的泛知识课程，但预判发现竞争密度过高且获客成本倒挂；"
    "现在调整为聚焦一二线中小制造厂老板的AI报价自动化诊断与模板交付，客单价2980元每周12小时即可起步；"
    "接下来1-2周重点验证10位厂长对399元诊断样表的付费意愿并到群里分享实测转化。"
)


class MockFeishuClient(object):
    """In-memory Feishu Bitable + Wiki + Docx + Drive Media mock."""

    def __init__(self):
        self.lock = threading.RLock()
        self.records = {
            "rec_alice": {
                "record_id": "rec_alice",
                "fields": {
                    w02_service.FIELD_NAME: "测试甲",
                    w02_service.MODULE_FIELDS[1]: "",
                    w02_service.MODULE_FIELDS[2]: "",
                    w02_service.MODULE_FIELDS[3]: "",
                    w02_service.FIELD_EXPECT: "1→4",
                },
            },
            "rec_bob": {
                "record_id": "rec_bob",
                "fields": {
                    w02_service.FIELD_NAME: "测试乙",
                    w02_service.MODULE_FIELDS[1]: "测试乙模块1历史作业一段话，原先思路调整后聚焦细分客群并验证首单转化。",
                    w02_service.MODULE_FIELDS[2]: "",
                    w02_service.MODULE_FIELDS[3]: "",
                    w02_service.FIELD_EXPECT: "2→5+",
                },
            },
            "rec_nodoc": {
                "record_id": "rec_nodoc",
                "fields": {
                    w02_service.FIELD_NAME: "无文档船员",
                    w02_service.MODULE_FIELDS[1]: "",
                    w02_service.MODULE_FIELDS[2]: "",
                    w02_service.MODULE_FIELDS[3]: "",
                    w02_service.FIELD_EXPECT: "",
                },
            },
        }
        # Separate 船员总表 (tblvPBcPTZXR0ulX) with distinct record_ids and team-wall fields
        self.master_records = {
            "mrec_alice": {
                "record_id": "mrec_alice",
                "fields": {
                    w02_service.FIELD_NAME: "测试甲",
                    "预期下限": "1–2档(副业/个体)",
                    "预期上限": "3–4档",
                    "精确预期": "1→4",
                },
            },
            "mrec_bob": {
                "record_id": "mrec_bob",
                "fields": {
                    w02_service.FIELD_NAME: "测试乙",
                    "预期下限": "1–2档(副业/个体)",
                    "预期上限": "5档+",
                    "精确预期": "2→5+",
                },
            },
            "mrec_nodoc": {
                "record_id": "mrec_nodoc",
                "fields": {
                    w02_service.FIELD_NAME: "无文档船员",
                },
            },
        }
        self.wiki_nodes = [
            {"node_token": "nod_alice", "obj_token": "doc_alice", "title": "实战船员：测试甲的成长记录", "obj_type": "docx"},
            {"node_token": "nod_bob", "obj_token": "doc_bob", "title": "实战船员：测试乙的成长记录", "obj_type": "docx"},
        ]
        self.docs = {
            "doc_alice": self._make_initial_doc("doc_alice"),
            "doc_bob": self._make_initial_doc("doc_bob"),
        }
        self.media = {}
        self.media_names = {}
        self.media_uploads = []
        self.calls = []
        self.fail_doc_write = False
        self.fail_bitable_put = False
        self.fail_master_put = False
        self.fail_bitable_upload = False
        self.fail_download_once = set()
        self.fail_download_always = set()
        self._seq = 0

    def _next_id(self, prefix):
        with self.lock:
            self._seq += 1
            return "%s_%d" % (prefix, self._seq)

    def _make_initial_doc(self, obj):
        return {
            "root_id": obj,
            "blocks": {
                obj: {"block_id": obj, "block_type": 1, "children": ["b_h1", "b_w01"]},
                "b_h1": {"block_id": "b_h1", "block_type": 3, "heading1": {"elements": [{"text_run": {"content": "六关进度"}}]}},
                "b_w01": {"block_id": "b_w01", "block_type": 4, "heading2": {"elements": [{"text_run": {"content": "W01 找方向"}}]}},
            },
        }

    def req(self, method, path, body=None, retry=True, timeout=30):
        with self.lock:
            self.calls.append((method, path))
            # Reject any attempt to INSERT into Bitable!
            if method == "POST" and "/bitable/v1/apps/" in path and path.endswith("/records"):
                raise AssertionError("STRICT VIOLATION: Bitable insert (POST /records) is forbidden!")

            if method == "POST" and "/records/search" in path:
                is_master = ("/tables/%s/" % w02_service.MASTER_TABLE) in path
                store = self.master_records if is_master else self.records
                filt = (body or {}).get("filter") or {}
                want_name = None
                for cond in filt.get("conditions") or []:
                    if cond.get("field_name") == w02_service.FIELD_NAME and cond.get("value"):
                        want_name = cond["value"][0]
                items = []
                for rec in store.values():
                    if want_name is None or rec["fields"].get(w02_service.FIELD_NAME) == want_name:
                        items.append({
                            "record_id": rec["record_id"],
                            "fields": dict(rec["fields"]),
                        })
                return 200, {"code": 0, "data": {"items": items, "has_more": False}}

            if method == "PUT" and "/bitable/v1/apps/" in path and "/records/" in path:
                is_master = ("/tables/%s/" % w02_service.MASTER_TABLE) in path
                if is_master and self.fail_master_put:
                    return 500, {"code": 9998, "msg": "injected_master_put_error"}
                if (not is_master) and self.fail_bitable_put:
                    return 500, {"code": 9999, "msg": "injected_put_error"}
                store = self.master_records if is_master else self.records
                rid = path.rsplit("/", 1)[-1]
                rec = store.get(rid)
                if not rec:
                    return 404, {"code": 1254043, "msg": "record not found"}
                rec["fields"].update((body or {}).get("fields") or {})
                return 200, {"code": 0, "data": {"record": rec}}

            if method == "GET" and "/wiki/v2/spaces/" in path and "/nodes" in path:
                return 200, {"code": 0, "data": {"items": list(self.wiki_nodes), "has_more": False}}

            m_blocks = re.match(r"^/docx/v1/documents/([^/]+)/blocks\?", path)
            if method == "GET" and m_blocks:
                obj = m_blocks.group(1)
                doc = self.docs.get(obj)
                if not doc:
                    return 404, {"code": 1770002, "msg": "doc not found"}
                return 200, {"code": 0, "data": {"items": list(doc["blocks"].values()), "has_more": False}}

            m_child = re.match(r"^/docx/v1/documents/([^/]+)/blocks/([^/]+)/children(?:\?|$)", path)
            if method == "POST" and m_child:
                if self.fail_doc_write:
                    return 500, {"code": 1770999, "msg": "injected_doc_error"}
                obj, parent_id = m_child.group(1), m_child.group(2)
                doc = self.docs[obj]
                parent = doc["blocks"][parent_id]
                idx = (body or {}).get("index", len(parent["children"]))
                created = []
                for spec in (body or {}).get("children") or []:
                    bt = spec.get("block_type")
                    if bt == 23:
                        view_id = self._next_id("view")
                        file_id = self._next_id("file")
                        fblk = {"block_id": file_id, "block_type": 23, "file": {"token": "", "name": ""}}
                        vblk = {"block_id": view_id, "block_type": 33, "children": [file_id]}
                        doc["blocks"][file_id] = fblk
                        doc["blocks"][view_id] = vblk
                        parent["children"].insert(idx, view_id)
                        idx += 1
                        created.append(vblk)
                    else:
                        bid = self._next_id("blk")
                        blk = dict(spec)
                        blk["block_id"] = bid
                        doc["blocks"][bid] = blk
                        parent["children"].insert(idx, bid)
                        idx += 1
                        created.append(blk)
                return 200, {"code": 0, "data": {"children": created}}

            m_del = re.match(r"^/docx/v1/documents/([^/]+)/blocks/([^/]+)/children/batch_delete$", path)
            if method == "DELETE" and m_del:
                obj, parent_id = m_del.group(1), m_del.group(2)
                doc = self.docs[obj]
                parent = doc["blocks"][parent_id]
                s_i = int((body or {}).get("start_index", 0))
                e_i = int((body or {}).get("end_index", s_i))
                del parent["children"][s_i:e_i]
                return 200, {"code": 0, "data": {}}

            m_patch = re.match(r"^/docx/v1/documents/([^/]+)/blocks/([^/]+)$", path)
            if method == "PATCH" and m_patch:
                obj, bid = m_patch.group(1), m_patch.group(2)
                doc = self.docs[obj]
                blk = doc["blocks"][bid]
                if "replace_image" in (body or {}):
                    tok = body["replace_image"]["token"]
                    blk["image"] = {"token": tok}
                if "replace_file" in (body or {}):
                    tok = body["replace_file"]["token"]
                    blk["file"] = {"token": tok, "name": self.media_names.get(tok, "")}
                return 200, {"code": 0, "data": {"block": blk}}

            return 404, {"code": 404, "msg": "mock unhandled: %s %s" % (method, path)}

    def upload_media(self, parent_type, parent_node, file_name, file_bytes, content_type="application/octet-stream", timeout=60):
        with self.lock:
            if parent_type == "bitable_file" and self.fail_bitable_upload:
                raise RuntimeError("injected_bitable_upload_error")
            tok = self._next_id("media")
            self.media[tok] = bytes(file_bytes)
            self.media_names[tok] = file_name
            self.media_uploads.append({
                "token": tok,
                "parent_type": parent_type,
                "parent_node": parent_node,
                "file_name": file_name,
                "size": len(file_bytes),
                "content_type": content_type,
            })
            return tok

    def download_media(self, file_token, attempts=3, timeout=60):
        with self.lock:
            if file_token in self.fail_download_always:
                raise RuntimeError("injected_download_timeout")
            if file_token in self.fail_download_once:
                self.fail_download_once.remove(file_token)
                # Simulate transient failure resolved by retry inside download_media
            if file_token not in self.media:
                raise RuntimeError("media_not_found")
            return self.media[file_token]


def _http_req(base_url, method, path, body=None, headers=None):
    hdrs = dict(headers or {})
    data = None
    if isinstance(body, (dict, list)):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    elif isinstance(body, bytes):
        data = body
    req = urllib.request.Request(base_url + path, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def _extract_cookie_pair(headers):
    for k, v in headers.items():
        if k.lower() == "set-cookie" and "w02_sid=" in v:
            return v.split(";", 1)[0].strip()
    return ""


class TestW02Homework(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        cls.mock = MockFeishuClient()
        w02_service.set_client(cls.mock)
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.OpcToolsHandler)
        cls.port = cls.httpd.server_address[1]
        cls.base_url = "http://127.0.0.1:%d" % cls.port
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        w02_service.set_client(None)
        shutil.rmtree(_TEST_TMP, ignore_errors=True)

    def setUp(self):
        self.mock = MockFeishuClient()
        w02_service.set_client(self.mock)
        bpath = w02_auth.get_bindings_path()
        if os.path.isfile(bpath):
            os.remove(bpath)
        w02_auth.reset_secret_cache()
        os.environ["W02_AUTH_MODE"] = "device"

    def _bind_device(self, name, extra_headers=None):
        st, hdrs, raw = _http_req(self.base_url, "GET", "/opc/api/w02/me", headers=extra_headers)
        self.assertEqual(st, 200)
        cookie = _extract_cookie_pair(hdrs)
        self.assertTrue(cookie.startswith("w02_sid="))
        st2, _, raw2 = _http_req(
            self.base_url,
            "POST",
            "/opc/api/w02/bind",
            body={"name": name},
            headers={"Cookie": cookie},
        )
        return cookie, st2, json.loads(raw2.decode("utf-8"))

    def _submit_multipart(self, cookie, fields, files):
        body, ct = feishu_api.build_multipart(fields, files)
        st, hdrs, raw = _http_req(
            self.base_url,
            "POST",
            "/opc/api/w02/submit",
            body=body,
            headers={"Cookie": cookie, "Content-Type": ct},
        )
        return st, hdrs, json.loads(raw.decode("utf-8"))

    def test_01_health_config_cors_and_cookie_security(self):
        st, hdrs, raw = _http_req(
            self.base_url,
            "GET",
            "/opc/api/w02/health",
            headers={"Origin": "https://evil.example.com"},
        )
        self.assertEqual(st, 200)
        data = json.loads(raw.decode("utf-8"))
        self.assertTrue(data["ok"])
        self.assertEqual(data["auth_mode"], "device")
        # CORS must NOT allow arbitrary origins
        self.assertNotIn("Access-Control-Allow-Origin", hdrs)

        # Allowed origin gets exact echo (not *)
        st_ok, hdrs_ok, _ = _http_req(
            self.base_url,
            "GET",
            "/opc/api/w02/health",
            headers={"Origin": "https://qiaoboose.com"},
        )
        self.assertEqual(st_ok, 200)
        self.assertEqual(hdrs_ok.get("Access-Control-Allow-Origin"), "https://qiaoboose.com")

        # HTTPS forwarded proto adds Secure + Path=/opc/ + HttpOnly + SameSite=Lax
        st_me, hdrs_me, _ = _http_req(
            self.base_url,
            "GET",
            "/opc/api/w02/me",
            headers={"X-Forwarded-Proto": "https", "Host": "qiaoboose.com"},
        )
        self.assertEqual(st_me, 200)
        sc = hdrs_me.get("Set-Cookie", "")
        self.assertIn("w02_sid=", sc)
        self.assertIn("Path=/opc/", sc)
        self.assertIn("HttpOnly", sc)
        self.assertIn("SameSite=Lax", sc)
        self.assertIn("Secure", sc)

        # /config returns official 3-stage titles & live skill_ready
        st_cfg, _, raw_cfg = _http_req(self.base_url, "GET", "/opc/api/w02/config")
        self.assertEqual(st_cfg, 200)
        cfg = json.loads(raw_cfg.decode("utf-8"))
        self.assertTrue(cfg["ok"])
        self.assertEqual(cfg["stages"]["1"]["official_name"], "预期1～2｜找需求切入点，检查初版商业模式")
        self.assertEqual(cfg["stages"]["2"]["official_name"], "预期3～4｜竞品KSF和规模放量分析")
        self.assertEqual(cfg["stages"]["3"]["official_name"], "预期5+｜市场终局和天花板分析")
        self.assertTrue(cfg["stages"]["1"]["skill_ready"])
        self.assertTrue(cfg["stages"]["2"]["skill_ready"])
        self.assertTrue(cfg["stages"]["3"]["skill_ready"])
        self.assertEqual(cfg["stages"]["1"]["skill_version"], "V1.9")
        self.assertEqual(cfg["stages"]["2"]["skill_version"], "V2.5")
        self.assertEqual(cfg["stages"]["3"]["skill_version"], "V2.4")
        self.assertIn("I1Y6wcJ6ai5reYkpZDaci4VwnCc", cfg["stages"]["1"]["guide_url"])
        self.assertIn("SHZhw6UUlizHKCkurvOcLqwUnFe", cfg["stages"]["2"]["guide_url"])
        self.assertIn("FZSWw9c0EiNIiUkMko9cy7B8nCf", cfg["stages"]["3"]["guide_url"])

    def test_02_unbound_access_rejected_401(self):
        for path in ("/opc/api/w02/status?name=%E6%B5%8B%E8%AF%95%E7%94%B2", "/opc/api/w02/history?name=%E6%B5%8B%E8%AF%95%E7%94%B2"):
            st, _, raw = _http_req(self.base_url, "GET", path)
            self.assertEqual(st, 401)
            self.assertFalse(json.loads(raw.decode("utf-8"))["ok"])

        st_exp, _, _ = _http_req(self.base_url, "POST", "/opc/api/w02/expect", body={"name": "测试甲", "expect": "2→4"})
        self.assertEqual(st_exp, 401)

        body, ct = feishu_api.build_multipart({"name": "测试甲", "module": "1", "summary": SAMPLE_SUMMARY}, {})
        st_sub, _, _ = _http_req(self.base_url, "POST", "/opc/api/w02/submit", body=body, headers={"Content-Type": ct})
        self.assertEqual(st_sub, 401)

    def test_03_multi_device_binding_impersonation_guard_and_unbind_cli(self):
        # Names list
        st_n, _, raw_n = _http_req(self.base_url, "GET", "/opc/api/w02/names")
        self.assertEqual(st_n, 200)
        names = json.loads(raw_n.decode("utf-8"))["names"]
        self.assertEqual(sorted(names), ["无文档船员", "测试乙", "测试甲"])

        # Bind device 1 and device 2 to same crew member 测试甲
        c1, st1, d1 = self._bind_device("测试甲")
        self.assertEqual(st1, 200)
        self.assertTrue(d1["bound"])
        self.assertEqual(d1["devices"], 1)

        c2, st2, d2 = self._bind_device("测试甲")
        self.assertEqual(st2, 200)
        self.assertEqual(d2["devices"], 2)

        # Bound device cannot rebind to 测试乙
        st_re, _, _ = _http_req(self.base_url, "POST", "/opc/api/w02/bind", body={"name": "测试乙"}, headers={"Cookie": c1})
        self.assertEqual(st_re, 409)

        # Bound device querying ?name=测试乙 STILL gets own 测试甲 status (no impersonation)
        st_s, _, raw_s = _http_req(
            self.base_url,
            "GET",
            "/opc/api/w02/status?name=" + urllib.parse.quote("测试乙"),
            headers={"Cookie": c1},
        )
        self.assertEqual(st_s, 200)
        sdata = json.loads(raw_s.decode("utf-8"))
        self.assertEqual(sdata["name"], "测试甲")
        self.assertEqual(sdata["unlockedMax"], 1)

        # unbind.py CLI: list, single-device unbind, rebind --to, issue-code & bind via code
        self.assertEqual(w02_unbind.main(["list"]), 0)
        oid1 = w02_auth.openid_from_cookie(c1)
        self.assertEqual(w02_unbind.main([oid1, "--to", "测试乙"]), 0)
        st_after, _, raw_after = _http_req(self.base_url, "GET", "/opc/api/w02/me", headers={"Cookie": c1})
        self.assertEqual(st_after, 200)
        self.assertEqual(json.loads(raw_after.decode("utf-8"))["name"], "测试乙")

        # issue-code + bind device 3 via 8-char code
        self.assertEqual(w02_unbind.main(["issue-code", "测试甲"]), 0)
        codes = w02_auth.list_codes()
        self.assertEqual(len(codes), 1)
        code = list(codes.keys())[0]
        st_me3, hdrs3, _ = _http_req(self.base_url, "GET", "/opc/api/w02/me")
        c3 = _extract_cookie_pair(hdrs3)
        st_b3, _, raw_b3 = _http_req(self.base_url, "POST", "/opc/api/w02/bind", body={"code": code}, headers={"Cookie": c3})
        self.assertEqual(st_b3, 200)
        self.assertEqual(json.loads(raw_b3.decode("utf-8"))["name"], "测试甲")
        # Code is single-use
        self.assertEqual(len(w02_auth.list_codes()), 0)

        # Unbind all devices of 测试甲 by nickname
        self.assertEqual(w02_unbind.main(["测试甲"]), 0)
        self.assertEqual(w02_auth.devices_of("rec_alice"), [])

    def test_04_expect_sync_validation(self):
        c1, _, _ = self._bind_device("测试甲")
        # Invalid range lower > upper
        st_bad, _, raw_bad = _http_req(
            self.base_url, "POST", "/opc/api/w02/expect", body={"expect": "4→3"}, headers={"Cookie": c1}
        )
        self.assertEqual(st_bad, 400)
        self.assertFalse(json.loads(raw_bad.decode("utf-8"))["ok"])

        # Valid update
        st_ok, _, raw_ok = _http_req(
            self.base_url, "POST", "/opc/api/w02/expect", body={"expect": "2->5+"}, headers={"Cookie": c1}
        )
        self.assertEqual(st_ok, 200)
        self.assertEqual(json.loads(raw_ok.decode("utf-8"))["expect"], "2→5+")
        self.assertEqual(self.mock.records["rec_alice"]["fields"][w02_service.FIELD_EXPECT], "2→5+")

        # Status reflects updated expect (cache invalidated)
        st_s, _, raw_s = _http_req(self.base_url, "GET", "/opc/api/w02/status", headers={"Cookie": c1})
        self.assertEqual(json.loads(raw_s.decode("utf-8"))["expect"], "2→5+")
        # Master table team-wall expect columns MUST remain untouched
        m_fields = self.mock.master_records["mrec_alice"]["fields"]
        self.assertEqual(m_fields["预期下限"], "1–2档(副业/个体)")
        self.assertEqual(m_fields["预期上限"], "3–4档")
        self.assertEqual(m_fields["精确预期"], "1→4")

    def test_05_submit_validations_ladder_doc_first_and_idempotency(self):
        c1, _, _ = self._bind_device("测试甲")

        # 1) Ladder guard: cannot submit module 2 before module 1
        st, _, d = self._submit_multipart(
            c1,
            {"module": "2", "summary": SAMPLE_SUMMARY},
            {"md_file": ("r.md", SAMPLE_MD, "text/markdown"), "image_file": ("f.png", SAMPLE_PNG, "image/png")},
        )
        self.assertEqual(st, 400)
        self.assertIn("第 1 档", d["error"])

        # 2) Fake image header rejected
        st, _, d = self._submit_multipart(
            c1,
            {"module": "1", "summary": SAMPLE_SUMMARY},
            {"md_file": ("r.md", SAMPLE_MD, "text/markdown"), "image_file": ("fake.png", b"NOT_A_PNG_IMAGE", "image/png")},
        )
        self.assertEqual(st, 400)
        self.assertIn("图片格式不支持", d["error"])

        # 3) Wrong report extension rejected
        st, _, d = self._submit_multipart(
            c1,
            {"module": "1", "summary": SAMPLE_SUMMARY},
            {"md_file": ("r.txt", SAMPLE_MD, "text/plain"), "image_file": ("f.png", SAMPLE_PNG, "image/png")},
        )
        self.assertEqual(st, 400)
        self.assertIn(".md", d["error"])

        # 4) Too-short summary rejected
        st, _, d = self._submit_multipart(
            c1,
            {"module": "1", "summary": "太短了"},
            {"md_file": ("r.md", SAMPLE_MD, "text/markdown"), "image_file": ("f.png", SAMPLE_PNG, "image/png")},
        )
        self.assertEqual(st, 400)
        self.assertIn("太短", d["error"])

        # 5) Docx write failure MUST NOT update Bitable progress!
        self.mock.fail_doc_write = True
        st, _, d = self._submit_multipart(
            c1,
            {"module": "1", "summary": SAMPLE_SUMMARY},
            {"md_file": ("r1.md", SAMPLE_MD, "text/markdown"), "image_file": ("f1.png", SAMPLE_PNG, "image/png")},
        )
        self.assertEqual(st, 400)
        self.assertEqual(self.mock.records["rec_alice"]["fields"][w02_service.MODULE_FIELDS[1]], "")
        self.mock.fail_doc_write = False

        # 6) Valid module 1 submit -> unlocks stage 2, writes doc + 船员总表 3 cols + 进度跟踪表
        st, _, d = self._submit_multipart(
            c1,
            {"name": "测试乙", "module": "1", "summary": SAMPLE_SUMMARY},  # forged name ignored!
            {"md_file": ("第2站_模块1报告.md", SAMPLE_MD, "text/markdown"), "image_file": ("模块1_五步法.png", SAMPLE_PNG, "image/png")},
        )
        self.assertEqual(st, 200)
        self.assertTrue(d["ok"])
        self.assertEqual(d["name"], "测试甲")
        self.assertEqual(d["unlockedMax"], 2)
        self.assertFalse(d["passed"])
        self.assertEqual(self.mock.records["rec_alice"]["fields"][w02_service.MODULE_FIELDS[1]], SAMPLE_SUMMARY)
        # Verify 船员总表 (tblvPBcPTZXR0ulX) synced all 3 columns with real bitable_file tokens
        m_alice = self.mock.master_records["mrec_alice"]["fields"]
        self.assertEqual(m_alice["W02-模块1-一句话"], SAMPLE_SUMMARY)
        self.assertEqual(len(m_alice["W02-模块1-五步法图"]), 1)
        self.assertEqual(len(m_alice["W02-模块1-完整报告md"]), 1)
        m1_img_tok_v1 = m_alice["W02-模块1-五步法图"][0]["file_token"]
        m1_md_tok_v1 = m_alice["W02-模块1-完整报告md"][0]["file_token"]
        self.assertEqual(self.mock.media[m1_img_tok_v1], SAMPLE_PNG)
        self.assertEqual(self.mock.media[m1_md_tok_v1], SAMPLE_MD)
        bitable_uploads = [u for u in self.mock.media_uploads if u["parent_type"] == "bitable_file"]
        self.assertEqual(len(bitable_uploads), 2)
        self.assertTrue(all(u["parent_node"] == w02_service.APP for u in bitable_uploads))
        self.assertEqual(d["master"]["record_id"], "mrec_alice")
        self.assertEqual(d["master"]["image_token"], m1_img_tok_v1)
        self.assertEqual(d["master"]["report_token"], m1_md_tok_v1)

        # 7) Idempotent overwrite resubmit of module 1 does NOT duplicate blocks and updates master col 1
        root_id, kids_before, _, _, _ = feishu_api.snap_doc(self.mock, "doc_alice")
        st_re, _, d_re = self._submit_multipart(
            c1,
            {"module": "1", "summary": SAMPLE_SUMMARY + "（修订版）"},
            {"md_file": ("stage1_v2.md", SAMPLE_MD + b"\nV2\n", "text/markdown"), "image_file": ("l1.jpg", SAMPLE_JPG, "image/jpeg")},
        )
        self.assertEqual(st_re, 200)
        _, kids_after, texts_after, bts_after, _ = feishu_api.snap_doc(self.mock, "doc_alice")
        self.assertEqual(len(kids_after), len(kids_before))
        self.assertIn("W02 做预判", texts_after)
        self.assertIn("模块1", texts_after)
        self.assertEqual(m_alice["W02-模块1-一句话"], SAMPLE_SUMMARY + "（修订版）")
        m1_img_tok_v2 = m_alice["W02-模块1-五步法图"][0]["file_token"]
        m1_md_tok_v2 = m_alice["W02-模块1-完整报告md"][0]["file_token"]
        self.assertNotEqual(m1_img_tok_v2, m1_img_tok_v1)
        self.assertNotEqual(m1_md_tok_v2, m1_md_tok_v1)

        # 8) Module 2 (WebP image) -> unlocks 3; Module 3 -> passed=True; resubmit M1 leaves M2/M3 intact
        st2, _, d2 = self._submit_multipart(
            c1,
            {"module": "2", "summary": SAMPLE_SUMMARY + "【M2】"},
            {"md_file": ("stage2.md", SAMPLE_MD + b"\nM2\n", "text/markdown"), "image_file": ("l2.webp", SAMPLE_WEBP, "image/webp")},
        )
        self.assertEqual(st2, 200)
        self.assertEqual(d2["unlockedMax"], 3)
        self.assertEqual(m_alice["W02-模块2-一句话"], SAMPLE_SUMMARY + "【M2】")
        m2_img_tok = m_alice["W02-模块2-五步法图"][0]["file_token"]
        m2_md_tok = m_alice["W02-模块2-完整报告md"][0]["file_token"]

        st3, _, d3 = self._submit_multipart(
            c1,
            {"module": "3", "summary": SAMPLE_SUMMARY + "【M3】"},
            {"md_file": ("stage3.md", SAMPLE_MD + b"\nM3\n", "text/markdown"), "image_file": ("l3.png", SAMPLE_PNG, "image/png")},
        )
        self.assertEqual(st3, 200)
        self.assertTrue(d3["passed"])
        self.assertEqual(m_alice["W02-模块3-一句话"], SAMPLE_SUMMARY + "【M3】")
        m3_img_tok = m_alice["W02-模块3-五步法图"][0]["file_token"]
        m3_md_tok = m_alice["W02-模块3-完整报告md"][0]["file_token"]

        # Re-submitting module 1 MUST NOT overwrite module 2 or module 3 columns on 船员总表
        st_re2, _, _ = self._submit_multipart(
            c1,
            {"module": "1", "summary": SAMPLE_SUMMARY + "（修订版2）"},
            {"md_file": ("stage1_v3.md", SAMPLE_MD + b"\nV2\nV3\n", "text/markdown"), "image_file": ("l1_v3.jpg", SAMPLE_JPG, "image/jpeg")},
        )
        self.assertEqual(st_re2, 200)
        self.assertEqual(m_alice["W02-模块1-一句话"], SAMPLE_SUMMARY + "（修订版2）")
        self.assertEqual(m_alice["W02-模块2-一句话"], SAMPLE_SUMMARY + "【M2】")
        self.assertEqual(m_alice["W02-模块2-五步法图"][0]["file_token"], m2_img_tok)
        self.assertEqual(m_alice["W02-模块2-完整报告md"][0]["file_token"], m2_md_tok)
        self.assertEqual(m_alice["W02-模块3-一句话"], SAMPLE_SUMMARY + "【M3】")
        self.assertEqual(m_alice["W02-模块3-五步法图"][0]["file_token"], m3_img_tok)
        self.assertEqual(m_alice["W02-模块3-完整报告md"][0]["file_token"], m3_md_tok)
        # Other crew member's master record MUST remain completely untouched
        self.assertNotIn("W02-模块1-一句话", self.mock.master_records["mrec_bob"]["fields"])

        # 9) Lazy history fetch returns data URL + full report text; error is NOT cached
        st_h, _, raw_h = _http_req(self.base_url, "GET", "/opc/api/w02/history", headers={"Cookie": c1})
        self.assertEqual(st_h, 200)
        hdata = json.loads(raw_h.decode("utf-8"))
        self.assertTrue(hdata["ok"])
        self.assertTrue(hdata["modules"]["1"]["hasImage"])
        self.assertTrue(hdata["modules"]["1"]["image"].startswith("data:image/jpeg;base64,"))
        self.assertTrue(hdata["modules"]["1"]["hasReport"])
        self.assertIn("V2", hdata["modules"]["1"]["reportText"])

        # Inject media failure -> returns imageError and does NOT cache
        w02_service.invalidate_history_cache("测试甲")
        _, mods = w02_service._read_doc_modules(self.mock, "测试甲")
        img_tok_1 = mods[1]["image_token"]
        self.mock.fail_download_always.add(img_tok_1)
        h_fail = w02_service.get_history("测试甲")
        self.assertIn("imageError", h_fail["modules"]["1"])
        self.assertNotIn("测试甲", w02_service._HISTORY_CACHE)
        self.mock.fail_download_always.remove(img_tok_1)
        h_ok = w02_service.get_history("测试甲")
        self.assertTrue(h_ok["modules"]["1"]["hasImage"])

    def test_05b_master_table_error_propagation_no_silent_swallow(self):
        c1, _, _ = self._bind_device("测试甲")

        # 1) Bitable media upload failure -> explicit 400 error, neither master nor tracking updated
        self.mock.fail_bitable_upload = True
        st, _, d = self._submit_multipart(
            c1,
            {"module": "1", "summary": SAMPLE_SUMMARY},
            {"md_file": ("r1.md", SAMPLE_MD, "text/markdown"), "image_file": ("f1.png", SAMPLE_PNG, "image/png")},
        )
        self.assertEqual(st, 400)
        self.assertFalse(d["ok"])
        self.assertIn("同步船员总表失败", d["error"])
        self.assertIn("injected_bitable_upload_error", d["error"])
        self.assertNotIn("W02-模块1-一句话", self.mock.master_records["mrec_alice"]["fields"])
        self.assertEqual(self.mock.records["rec_alice"]["fields"][w02_service.MODULE_FIELDS[1]], "")
        self.mock.fail_bitable_upload = False

        # 2) Master table PUT failure -> explicit 400 error, tracking table NOT updated
        self.mock.fail_master_put = True
        st2, _, d2 = self._submit_multipart(
            c1,
            {"module": "1", "summary": SAMPLE_SUMMARY},
            {"md_file": ("r1.md", SAMPLE_MD, "text/markdown"), "image_file": ("f1.png", SAMPLE_PNG, "image/png")},
        )
        self.assertEqual(st2, 400)
        self.assertFalse(d2["ok"])
        self.assertIn("同步船员总表失败", d2["error"])
        self.assertIn("injected_master_put_error", d2["error"])
        self.assertEqual(self.mock.records["rec_alice"]["fields"][w02_service.MODULE_FIELDS[1]], "")
        self.mock.fail_master_put = False

        # 3) Missing crew row in 船员总表 -> explicit 400 error (strictly never inserts!)
        saved_master = self.mock.master_records.pop("mrec_alice")
        try:
            st3, _, d3 = self._submit_multipart(
                c1,
                {"module": "1", "summary": SAMPLE_SUMMARY},
                {"md_file": ("r1.md", SAMPLE_MD, "text/markdown"), "image_file": ("f1.png", SAMPLE_PNG, "image/png")},
            )
            self.assertEqual(st3, 400)
            self.assertFalse(d3["ok"])
            self.assertIn("船员总表中未找到", d3["error"])
            self.assertEqual(self.mock.records["rec_alice"]["fields"][w02_service.MODULE_FIELDS[1]], "")
        finally:
            self.mock.master_records["mrec_alice"] = saved_master

    def test_05c_gated_guide_passwords_never_leak_before_unlock(self):
        old_p2 = os.environ.get("W02_STAGE2_GUIDE_PASSWORD")
        old_p3 = os.environ.get("W02_STAGE3_GUIDE_PASSWORD")
        os.environ["W02_STAGE2_GUIDE_PASSWORD"] = "TEST_S2_PWD_999"
        os.environ["W02_STAGE3_GUIDE_PASSWORD"] = "TEST_S3_PWD_888"
        try:
            # 1) Public /config MUST NEVER leak plaintext passwords
            st_cfg, _, raw_cfg = _http_req(self.base_url, "GET", "/opc/api/w02/config")
            self.assertEqual(st_cfg, 200)
            raw_cfg_text = raw_cfg.decode("utf-8")
            self.assertNotIn("TEST_S2_PWD_999", raw_cfg_text)
            self.assertNotIn("TEST_S3_PWD_888", raw_cfg_text)
            cfg = json.loads(raw_cfg_text)
            self.assertEqual(cfg["stages"]["1"]["guide_password"], "")
            self.assertEqual(cfg["stages"]["2"]["guide_password"], "")
            self.assertEqual(cfg["stages"]["3"]["guide_password"], "")
            self.assertFalse(cfg["stages"]["1"]["has_password"])
            self.assertTrue(cfg["stages"]["2"]["has_password"])
            self.assertTrue(cfg["stages"]["3"]["has_password"])

            # 2) unlockedMax == 1: /status MUST NOT return Stage 2 or Stage 3 passwords
            c1, _, bind_res = self._bind_device("测试甲")
            self.assertEqual(bind_res["status"]["unlockedMax"], 1)
            self.assertNotIn("TEST_S2_PWD_999", json.dumps(bind_res))
            self.assertNotIn("TEST_S3_PWD_888", json.dumps(bind_res))

            st_s1, _, raw_s1 = _http_req(self.base_url, "GET", "/opc/api/w02/status", headers={"Cookie": c1})
            self.assertEqual(st_s1, 200)
            s1_text = raw_s1.decode("utf-8")
            self.assertNotIn("TEST_S2_PWD_999", s1_text)
            self.assertNotIn("TEST_S3_PWD_888", s1_text)
            s1 = json.loads(s1_text)
            self.assertTrue(s1["unlocked_guides"]["1"]["unlocked"])
            self.assertFalse(s1["unlocked_guides"]["2"]["unlocked"])
            self.assertEqual(s1["unlocked_guides"]["2"]["guide_password"], "")
            self.assertFalse(s1["unlocked_guides"]["3"]["unlocked"])
            self.assertEqual(s1["unlocked_guides"]["3"]["guide_password"], "")

            # 3) Submit Stage 1 -> unlockedMax == 2: returns Stage 2 password ONLY (NOT Stage 3!)
            st_sub1, _, d_sub1 = self._submit_multipart(
                c1,
                {"module": "1", "summary": SAMPLE_SUMMARY},
                {"md_file": ("s1.md", SAMPLE_MD, "text/markdown"), "image_file": ("s1.png", SAMPLE_PNG, "image/png")},
            )
            self.assertEqual(st_sub1, 200)
            self.assertEqual(d_sub1["unlockedMax"], 2)
            self.assertTrue(d_sub1["unlocked_guides"]["2"]["unlocked"])
            self.assertEqual(d_sub1["unlocked_guides"]["2"]["guide_password"], "TEST_S2_PWD_999")
            self.assertFalse(d_sub1["unlocked_guides"]["3"]["unlocked"])
            self.assertEqual(d_sub1["unlocked_guides"]["3"]["guide_password"], "")

            st_s2, _, raw_s2 = _http_req(self.base_url, "GET", "/opc/api/w02/status", headers={"Cookie": c1})
            self.assertEqual(st_s2, 200)
            s2_text = raw_s2.decode("utf-8")
            self.assertIn("TEST_S2_PWD_999", s2_text)
            self.assertNotIn("TEST_S3_PWD_888", s2_text)
            s2 = json.loads(s2_text)
            self.assertEqual(s2["unlocked_guides"]["2"]["guide_password"], "TEST_S2_PWD_999")
            self.assertEqual(s2["unlocked_guides"]["3"]["guide_password"], "")

            # 4) Submit Stage 2 -> unlockedMax == 3: returns BOTH Stage 2 and Stage 3 passwords
            st_sub2, _, d_sub2 = self._submit_multipart(
                c1,
                {"module": "2", "summary": SAMPLE_SUMMARY},
                {"md_file": ("s2.md", SAMPLE_MD, "text/markdown"), "image_file": ("s2.png", SAMPLE_PNG, "image/png")},
            )
            self.assertEqual(st_sub2, 200)
            self.assertEqual(d_sub2["unlockedMax"], 3)
            self.assertEqual(d_sub2["unlocked_guides"]["2"]["guide_password"], "TEST_S2_PWD_999")
            self.assertEqual(d_sub2["unlocked_guides"]["3"]["guide_password"], "TEST_S3_PWD_888")

            st_s3, _, raw_s3 = _http_req(self.base_url, "GET", "/opc/api/w02/status", headers={"Cookie": c1})
            self.assertEqual(st_s3, 200)
            s3 = json.loads(raw_s3.decode("utf-8"))
            self.assertEqual(s3["unlocked_guides"]["2"]["guide_password"], "TEST_S2_PWD_999")
            self.assertEqual(s3["unlocked_guides"]["3"]["guide_password"], "TEST_S3_PWD_888")
        finally:
            if old_p2 is None:
                os.environ.pop("W02_STAGE2_GUIDE_PASSWORD", None)
            else:
                os.environ["W02_STAGE2_GUIDE_PASSWORD"] = old_p2
            if old_p3 is None:
                os.environ.pop("W02_STAGE3_GUIDE_PASSWORD", None)
            else:
                os.environ["W02_STAGE3_GUIDE_PASSWORD"] = old_p3

    def test_06_concurrent_submits_isolated(self):
        c1, _, _ = self._bind_device("测试甲")
        results = []

        def _worker(idx):
            st, _, d = self._submit_multipart(
                c1,
                {"module": "1", "summary": SAMPLE_SUMMARY + ("#%d" % idx)},
                {"md_file": ("c_%d.md" % idx, SAMPLE_MD, "text/markdown"), "image_file": ("c_%d.png" % idx, SAMPLE_PNG, "image/png")},
            )
            results.append((st, d.get("ok")))

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(results), 3)
        self.assertTrue(all(st == 200 and ok for st, ok in results))

    def test_07_skill_downloads_hot_swap_and_path_traversal(self):
        # All 3 final sealed Skill zips return HTTP 200 with exact expected SHA-256
        expected_sha = {
            "1": (106628, "a8bd66385abcc3d15e960280bb4524de2c0e453a15218b959b4389043cb55f90"),
            "2": (155499, "4a95c92a0b05aed3de60ea4a364fa4ad2ec69026f847c78a3a2afbdf246f1245"),
            "3": (155493, "e43e15908dd8341176d5da2158b4369af96042b7aeb010f0e8258d8c680530ad"),
        }
        for st_num, (exp_len, exp_hash) in expected_sha.items():
            st, hdrs, raw = _http_req(self.base_url, "GET", "/opc/api/w02/skill?stage=" + st_num)
            self.assertEqual(st, 200)
            self.assertEqual(hdrs.get("Content-Type"), "application/zip")
            self.assertEqual(len(raw), exp_len)
            self.assertEqual(hashlib.sha256(raw).hexdigest(), exp_hash)
            zf = zipfile.ZipFile(io.BytesIO(raw))
            self.assertGreater(len(zf.namelist()), 0)

        # Path traversal blocked with 400
        for bad in ("../config.py", "../../etc/passwd", "1/../server.py", "99"):
            st_bad, _, _ = _http_req(self.base_url, "GET", "/opc/api/w02/skill?stage=" + urllib.parse.quote(bad))
            self.assertEqual(st_bad, 400)

        # Missing skill dir returns friendly 404 JSON + hot-swap immediately becomes 200
        hot_dir = os.path.join(_TEST_TMP, "hot_skills")
        os.makedirs(hot_dir, exist_ok=True)
        old_env = os.environ.get("W02_SKILLS_DIR")
        os.environ["W02_SKILLS_DIR"] = hot_dir
        try:
            st_missing, _, raw_missing = _http_req(self.base_url, "GET", "/opc/api/w02/skill?stage=3")
            self.assertEqual(st_missing, 404)
            d_miss = json.loads(raw_missing.decode("utf-8"))
            self.assertFalse(d_miss["ok"])
            self.assertFalse(d_miss["skill_ready"])

            z3_path = os.path.join(hot_dir, "opc-s2-stage3-ceiling.zip")
            with zipfile.ZipFile(z3_path, "w") as zf:
                zf.writestr("SKILL.md", "# Stage 3 Hot Swap Test")
            st_hot, _, _ = _http_req(self.base_url, "GET", "/opc/api/w02/skill?stage=3")
            self.assertEqual(st_hot, 200)
            cfg_hot = stage_config.get_public_config()
            self.assertTrue(cfg_hot["stages"]["3"]["skill_ready"])
        finally:
            if old_env is None:
                os.environ.pop("W02_SKILLS_DIR", None)
            else:
                os.environ["W02_SKILLS_DIR"] = old_env

    def test_08_static_html_audit_and_py36_ast(self):
        html_path = _REPO_ROOT / "opc" / "w02" / "index.html"
        self.assertTrue(html_path.is_file())
        html = html_path.read_text(encoding="utf-8")

        # Required meta & official 3-stage titles & recommended tools
        self.assertIn('name="robots" content="noindex, nofollow"', html)
        self.assertIn("预期1～2｜找需求切入点，检查初版商业模式", html)
        self.assertIn("预期3～4｜竞品KSF和规模放量分析", html)
        self.assertIn("预期5+｜市场终局和天花板分析", html)
        self.assertIn("豆包工作台云电脑", html)
        self.assertIn("WorkBuddy", html)
        self.assertIn("Antigravity", html)
        self.assertIn("Claude Code", html)
        self.assertIn("Codex", html)
        self.assertIn("Cursor", html)
        self.assertIn("/opc/api/w02", html)
        self.assertIn("船员总表（三件套：一句话 + 五步法图 + md 报告）", html)

        # Forbidden tokens must have 0 matches
        forbidden = [
            "web_prompt.md",
            "网页通用提示词",
            "dify.ai",
            "Dify",
            "陪跑",
            "保回本",
            "A轨",
            "A 轨",
            "B轨",
            "B 轨",
            "双轨",
            "70/64",
            "71.4",
            "127.0.0.1",
            "AGY-ANNOTATE",
            "feishu_secret",
            "一键复制大群打卡文案",
        ]
        for token in forbidden:
            self.assertNotIn(token, html, "Forbidden token found in opc/w02/index.html: %r" % token)
        # Ensure stage_config.json and index.html in public repo contain ZERO hardcoded guide passwords
        cfg_json = json.loads((_OPC_TOOLS_DIR / "w02_assets" / "stage_config.json").read_text(encoding="utf-8"))
        for st_num in ("1", "2", "3"):
            self.assertEqual((cfg_json["stages"][st_num].get("guide_password") or ""), "")
        self.assertEqual(len(re.findall(r"guidePassword:\s*''", html)), 3)
        self.assertIsNone(
            re.search(r"cli_[a-zA-Z0-9]{8,}", html),
            "Feishu app_id pattern found in opc/w02/index.html",
        )

        # All W02 python files must parse cleanly under Python 3.6 syntax
        py_files = [
            _OPC_TOOLS_DIR / "server.py",
            _OPC_TOOLS_DIR / "w02" / "__init__.py",
            _OPC_TOOLS_DIR / "w02" / "feishu_api.py",
            _OPC_TOOLS_DIR / "w02" / "auth.py",
            _OPC_TOOLS_DIR / "w02" / "stage_config.py",
            _OPC_TOOLS_DIR / "w02" / "service.py",
            _OPC_TOOLS_DIR / "w02" / "router.py",
            _OPC_TOOLS_DIR / "w02" / "unbind.py",
            _OPC_TOOLS_DIR / "test_w02_homework.py",
        ]
        for pf in py_files:
            src = pf.read_text(encoding="utf-8")
            ast.parse(src, filename=str(pf), feature_version=(3, 6))


if __name__ == "__main__":
    unittest.main(verbosity=2)
