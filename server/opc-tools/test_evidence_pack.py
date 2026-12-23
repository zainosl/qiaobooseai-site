#!/usr/bin/env python3
"""Automated unit & HTTP integration tests for POST /opc/api/evidence-pack, report_parser, and Python 3.6 compatibility."""

import ast
import http.client
import importlib.util
import json
from pathlib import Path
import re
import sys
import tempfile
import threading
import unittest
from typing import Any, Dict, List, Tuple

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

import config  # noqa: E402
import db  # noqa: E402
import evidence_collector  # noqa: E402
import feishu_client  # noqa: E402
import query_splitter  # noqa: E402
import report_parser  # noqa: E402

# Avoid collision with top-level namespace directory `server/` when invoked from repo root
if "server" in sys.modules and not hasattr(sys.modules["server"], "OpcToolsHandler"):
    _srv_spec = importlib.util.spec_from_file_location("opc_tools_server_mod", str(THIS_DIR / "server.py"))
    server = importlib.util.module_from_spec(_srv_spec)
    assert _srv_spec and _srv_spec.loader
    _srv_spec.loader.exec_module(server)
else:
    import server  # noqa: E402


class TestPython36Compatibility(unittest.TestCase):
    """Ensure all Python modules under server/opc-tools/ strictly satisfy Python 3.6 syntax & stdlib rules."""

    def test_all_py_files_parse_under_py36(self) -> None:
        py_files = sorted(THIS_DIR.glob("*.py"))
        self.assertGreaterEqual(len(py_files), 8)
        forbidden_imports = {"dataclasses"}
        forbidden_attrs = {"removeprefix", "removesuffix", "fromisoformat"}
        pep585_builtins = {"list", "dict", "set", "tuple", "frozenset", "type"}

        for pf in py_files:
            src = pf.read_text(encoding="utf-8")
            # Parse strictly with Python 3.6 grammar
            tree = ast.parse(src, filename=str(pf), feature_version=(3, 6))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".")[0], forbidden_imports, str(pf))
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertNotIn(mod.split(".")[0], forbidden_imports, str(pf))
                    if mod == "__future__":
                        for alias in node.names:
                            self.assertNotEqual(alias.name, "annotations", "from __future__ import annotations is Python 3.7+: %s" % pf)
                elif isinstance(node, ast.Attribute):
                    self.assertNotIn(node.attr, forbidden_attrs, "Python 3.7+ attr %s in %s" % (node.attr, pf))
                elif isinstance(node, ast.Subscript):
                    # Catch PEP 585 generic builtins used in annotations like list[str]
                    if isinstance(node.value, ast.Name) and node.value.id in pep585_builtins:
                        # Only flag if inside an annotation (check via parent pass below)
                        pass

            # Annotation-specific check: no PEP 585 builtins or `X | Y` unions
            def _check_ann(ann: Any) -> None:
                if ann is None:
                    return
                for n in ast.walk(ann):
                    if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name):
                        self.assertNotIn(
                            n.value.id,
                            pep585_builtins,
                            "PEP 585 builtin generic %s[...] in %s" % (n.value.id, pf),
                        )
                    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitOr):
                        self.fail("PEP 604 union syntax | in annotation in %s" % pf)

            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _check_ann(node.returns)
                    for arg in list(node.args.args) + list(node.args.kwonlyargs):
                        _check_ann(arg.annotation)
                    if node.args.vararg:
                        _check_ann(node.args.vararg.annotation)
                    if node.args.kwarg:
                        _check_ann(node.args.kwarg.annotation)
                elif isinstance(node, ast.AnnAssign):
                    _check_ann(node.annotation)


class TestEvidenceCleaningAndFormatting(unittest.TestCase):
    """Test deduplication, ad/spam filtering, PII scrubbing, [E01] numbering, and Markdown format."""

    def test_dedupe_ad_filter_pii_and_e01_numbering(self) -> None:
        fake_runners = {
            "bocha": lambda: (True, [
                {
                    "source": "bocha",
                    "title": "一人公司商业模式报价与交付复盘",
                    "url": "https://example.com/post/1?utm_source=test",
                    "snippet": "联系 13812345678 或 test@example.com 或 微信:abc_12345 咨询？实测交付周期 2 周最稳。",
                    "published_at": "2026-12-10T08:00:00Z",
                    "engagement": 10,
                },
                {
                    # Duplicate normalized URL (different utm + trailing slash)
                    "source": "bocha",
                    "title": "另一标题但URL完全相同",
                    "url": "https://example.com/post/1/?utm_medium=cpc",
                    "snippet": "重复URL应当被去重过滤掉，不应再次出现。",
                    "published_at": "2026-12-10",
                    "engagement": 5,
                },
                {
                    # Near-duplicate title (>72% bigram similarity)
                    "source": "bocha",
                    "title": "一人公司商业模式报价与交付复盘总结",
                    "url": "https://example.com/post/2",
                    "snippet": "与第一条高度相似的标题也应去重。",
                    "published_at": "2026-12-11",
                    "engagement": 5,
                },
                {
                    # Obvious ad / traffic bait
                    "source": "bocha",
                    "title": "招代理兼职日结日入过千",
                    "url": "https://example.com/ad/1",
                    "snippet": "加我免费领资料，扫码进群躺赚。",
                    "published_at": "2026-12-11",
                    "engagement": 999,
                },
                {
                    # Too short / empty noise
                    "source": "bocha",
                    "title": "蹲一个",
                    "url": "",
                    "snippet": "666",
                    "published_at": "",
                    "engagement": 1,
                },
            ]),
            "tikhub_xhs": lambda: (True, [
                {
                    "source": "xiaohongshu",
                    "title": "资深职场人做独立顾问踩过的三个报价坑",
                    "url": "https://www.xiaohongshu.com/explore/abc123",
                    "snippet": "赞:210/藏:150/评:42｜先卖轻量诊断单比直接卖高价年框更容易成交。",
                    "published_at": 1765324800,
                    "engagement": 600,
                },
            ]),
            "tikhub_douyin": lambda: (False, []),
            "tikhub_wechat": lambda: (True, [
                {
                    "source": "wechat",
                    "title": "轻合伙人模式如何突破一人公司百万天花板",
                    "url": "http://mp.weixin.qq.com/s/testwx1",
                    "snippet": "【商业复盘】价值观一致、能力互补的高级合伙人协作能显著降低管理内耗。",
                    "published_at": "2026-12-12",
                    "engagement": 30,
                },
            ]),
            "tavily": lambda: (True, [
                {
                    "source": "tavily",
                    "title": "Productized consulting pricing benchmark 2026",
                    "url": "https://indiehackers.com/post/bench1",
                    "snippet": "Solo consultants bundling audit plus sprint see 2x conversion over hourly billing.",
                    "published_at": "2026-12-09",
                    "engagement": 80,
                },
            ]),
        }

        res = evidence_collector.collect_evidence_pack(
            stage=2,
            keywords=["一人公司", "商业模式"],
            competitors=["某咨询"],
            region="上海",
            focus="轻合伙人",
            channel_runners=fake_runners,
        )
        stats = res["stats"]
        items = res["items"]
        md = res["evidence_md"]

        self.assertEqual(stats["total_raw"], 8)
        self.assertEqual(stats["ad_filtered"], 2)
        self.assertEqual(stats["deduped"], 2)
        self.assertEqual(stats["total_kept"], 4)
        self.assertEqual(stats["channels_ok"], ["bocha", "tavily", "tikhub_xhs", "tikhub_wechat"])
        self.assertEqual(stats["channels_failed"], ["tikhub_douyin"])

        # Sequential [E01]..[E04]
        self.assertEqual([it["id"] for it in items], ["E01", "E02", "E03", "E04"])
        for it in items:
            self.assertEqual(set(it.keys()), {"id", "source", "title", "url", "snippet", "published_at"})

        # PII scrubbed
        bocha_item = [it for it in items if it["source"] == "bocha"][0]
        self.assertNotIn("13812345678", bocha_item["snippet"])
        self.assertNotIn("test@example.com", bocha_item["snippet"])
        self.assertNotIn("abc_12345", bocha_item["snippet"])
        self.assertIn("[已脱敏手机号]", bocha_item["snippet"])
        self.assertIn("[已脱敏邮箱]", bocha_item["snippet"])

        # WeChat http upgraded to https
        wx_item = [it for it in items if it["source"] == "wechat"][0]
        self.assertTrue(wx_item["url"].startswith("https://"))

        # Markdown contract compliance
        self.assertIn("# 调研证据包（第2档｜预期3-4）", md)
        self.assertIn("## 一、检索摘要", md)
        self.assertIn("## 二、标准化证据清单", md)
        self.assertIn("### [E01] ", md)
        self.assertIn("### [E04] ", md)
        self.assertIn("- 来源：小红书", md)
        self.assertIn("- 来源：微信", md)
        self.assertIn("- 来源：博查网页", md)
        self.assertIn("- 来源：全网深搜", md)
        self.assertNotIn("- 来源：Tavily", md)

    def test_direct_url_cleaning_and_synthesis_all_channels(self) -> None:
        # _clean_public_url handles protocol-relative, http upgrade, and rejects invalid strings
        self.assertEqual(
            evidence_collector._clean_public_url("//mp.weixin.qq.com/s/abc123"),
            "https://mp.weixin.qq.com/s/abc123",
        )
        self.assertEqual(
            evidence_collector._clean_public_url("http://example.com/path"),
            "https://example.com/path",
        )
        self.assertEqual(evidence_collector._clean_public_url("not-a-url"), "")

        # Verify ranking prefers items with direct clickable URL over linkless items in same channel
        res = evidence_collector.collect_evidence_pack(
            stage=1,
            keywords=["一人公司"],
            max_items=1,
            channel_runners={
                "bocha": lambda: (True, [
                    {
                        "source": "bocha",
                        "title": "一人公司没有链接的摘录内容",
                        "url": "",
                        "snippet": "这是一条没有直达链接但热度很高的摘录内容。",
                        "published_at": "2026-12-20",
                        "engagement": 999,
                    },
                    {
                        "source": "bocha",
                        "title": "一人公司带直达链接的真实复盘",
                        "url": "https://zhihu.com/question/123456",
                        "snippet": "这是一条带真实可点击直达链接的市场复盘。",
                        "published_at": "2026-12-20",
                        "engagement": 10,
                    },
                ]),
            },
        )
        self.assertEqual(len(res["items"]), 1)
        self.assertEqual(res["items"][0]["url"], "https://zhihu.com/question/123456")
        self.assertIn("- 链接：https://zhihu.com/question/123456", res["evidence_md"])

        # Verify XHS note_id & Douyin aweme_id direct link synthesis via mocked _http_json
        orig_http = evidence_collector._http_json
        orig_tik = config.TIKHUB_API_KEY
        config.TIKHUB_API_KEY = "dummy_tik_key"
        try:
            def _fake_http(method: str, url: str, headers: Dict[str, str], params=None, json_body=None, timeout: int = 20):
                if "xiaohongshu" in url:
                    return {
                        "data": {
                            "data": {
                                "items": [
                                    {
                                        "note_info": {
                                            "note_id": "6789abcdef123456",
                                            "title": "一人公司定价避坑复盘",
                                            "desc": "实操验证过的一人公司服务定价区间分析",
                                            "liked_count": 88,
                                        }
                                    }
                                ]
                            }
                        }
                    }
                if "douyin" in url:
                    return {
                        "data": {
                            "business_data": [
                                {
                                    "aweme_info": {
                                        "aweme_id": "7456123456789012345",
                                        "desc": "一人公司获客避坑实测与报价拆解",
                                        "statistics": {"digg_count": 120, "comment_count": 15},
                                    }
                                }
                            ]
                        }
                    }
                if "wechat" in url:
                    return {
                        "data": {
                            "results": {
                                "data": [
                                    {
                                        "items": [
                                            {
                                                "title": "一人公司商业模式拆解",
                                                "desc": "聚焦真实案例与首单验证",
                                                "source": "商业观察",
                                                "doc_url": "//mp.weixin.qq.com/s/wx998877",
                                            }
                                        ]
                                    }
                                ]
                            }
                        }
                    }
                return {}

            evidence_collector._http_json = _fake_http
            ok_xhs, xhs_items = evidence_collector._fetch_tikhub_xhs("一人公司", {"一人", "公司"}, set(), 10)
            self.assertTrue(ok_xhs)
            self.assertEqual(xhs_items[0]["url"], "https://www.xiaohongshu.com/explore/6789abcdef123456")

            ok_dy, dy_items = evidence_collector._fetch_tikhub_douyin("一人公司", 10)
            self.assertTrue(ok_dy)
            self.assertEqual(dy_items[0]["url"], "https://www.douyin.com/video/7456123456789012345")

            ok_wx, wx_items = evidence_collector._fetch_tikhub_wechat("一人公司", 10)
            self.assertTrue(ok_wx)
            self.assertEqual(wx_items[0]["url"], "https://mp.weixin.qq.com/s/wx998877")
            self.assertIn("【来源：商业观察】", wx_items[0]["snippet"])
        finally:
            evidence_collector._http_json = orig_http
            config.TIKHUB_API_KEY = orig_tik

    def test_wechat_dict_source_parsing_no_raw_dict_leak(self) -> None:
        orig_http = evidence_collector._http_json
        orig_tik = config.TIKHUB_API_KEY
        config.TIKHUB_API_KEY = "dummy_tik_key"
        try:
            def _fake_wechat_http(method: str, url: str, headers: Dict[str, str], params=None, json_body=None, timeout: int = 20):
                return {
                    "data": {
                        "results": {
                            "data": [
                                {
                                    "items": [
                                        {
                                            "title": "企业资金体检如何做首单交付",
                                            "desc": "一线财务顾问分享企业资金体检定价与复盘经验",
                                            "source": {
                                                "dateTime": "2026/05/18",
                                                "tag": ["财务", "实操"],
                                                "title": "财务一线笔记",
                                            },
                                            "doc_url": "https://mp.weixin.qq.com/s/wx_dict_01",
                                        },
                                        {
                                            "title": "企业现金流诊断常见三大误区",
                                            "desc": "拆解小微企业资金体检报告的真实成交案例",
                                            "source": "{'dateTime': '2026/06/02', 'title': '现金流观察室'}",
                                            "doc_url": "http://mp.weixin.qq.com/s/wx_dict_02",
                                        },
                                    ]
                                }
                            ]
                        }
                    }
                }

            evidence_collector._http_json = _fake_wechat_http
            ok, wx_items = evidence_collector._fetch_tikhub_wechat("企业资金体检", 10)
            self.assertTrue(ok)
            self.assertEqual(len(wx_items), 2)

            it1, it2 = wx_items[0], wx_items[1]
            self.assertEqual(it1["published_at"], "2026-05-18")
            self.assertEqual(it1["url"], "https://mp.weixin.qq.com/s/wx_dict_01")
            self.assertIn("【来源：财务一线笔记】", it1["snippet"])
            self.assertNotIn("{", it1["snippet"])
            self.assertNotIn("dateTime", it1["snippet"])

            self.assertEqual(it2["published_at"], "2026-06-02")
            self.assertEqual(it2["url"], "https://mp.weixin.qq.com/s/wx_dict_02")
            self.assertIn("【来源：现金流观察室】", it2["snippet"])
            self.assertNotIn("{", it2["snippet"])
            self.assertNotIn("dateTime", it2["snippet"])
        finally:
            evidence_collector._http_json = orig_http
            config.TIKHUB_API_KEY = orig_tik

    def test_franchise_ad_filter_body_dedupe_domain_cap_drift_and_url_preservation(self) -> None:
        shared_body = (
            "这是一段关于自媒体个人IP私域获客诊断的深度复盘正文，详细记录了客户客单价、老客复购率与交付SOP。"
        )
        fake_runners = {
            "bocha": lambda: (True, [
                # Valid article 1 from sohu
                {
                    "source": "bocha",
                    "title": "自媒体个人IP私域获客诊断实战报价复盘",
                    "url": "https://www.sohu.com/a/valid_01",
                    "snippet": shared_body,
                    "published_at": "2026-12-10",
                    "engagement": 50,
                },
                # Syndicated reprint with rewritten title but identical body -> body Jaccard dedupe
                {
                    "source": "bocha",
                    "title": "2026做私域复购一定要看的避坑经验总结",
                    "url": "https://www.toutiao.com/article/reprint_01",
                    "snippet": "【今日头条】" + shared_body,
                    "published_at": "2026-12-11",
                    "engagement": 40,
                },
                # Valid article 2 from sohu (allowed, count=2)
                {
                    "source": "bocha",
                    "title": "个人IP私域转化率低的三个结构性原因",
                    "url": "https://m.sohu.com/a/valid_02",
                    "snippet": "针对高客单服务型个人IP，购后30天防失联机制比盲目追新流量更关键。",
                    "published_at": "2026-12-12",
                    "engagement": 45,
                },
                # Valid article 3 from sohu -> truncated by per-host cap (max 2 per base_host)
                {
                    "source": "bocha",
                    "title": "个人IP老客转介绍话术与复购节点设计",
                    "url": "https://www.sohu.com/a/valid_03",
                    "snippet": "通过固定节点复盘与老带新激励清单，客单3980元以上主理人复购率提升明显。",
                    "published_at": "2026-12-13",
                    "engagement": 30,
                },
                # Franchise promo soft-ad -> filtered
                {
                    "source": "bocha",
                    "title": "某教育品牌全国招商加盟费多少钱？整店输出总部扶持",
                    "url": "https://www.sohu.com/a/franchise_ad_1",
                    "snippet": "品牌加盟条件简单，欢迎免费考察，加盟热线 400-888-9999。",
                    "published_at": "2026-12-14",
                    "engagement": 100,
                },
                # Semantic drift: proxy IP -> filtered
                {
                    "source": "bocha",
                    "title": "个人动态IP代理收费价格表：高匿住宅IP独享套餐",
                    "url": "https://proxy.example.com/price",
                    "snippet": "全国动态代理IP按量计费，支持一键换IP软件与爬虫IP稳定线路。",
                    "published_at": "2026-12-14",
                    "engagement": 90,
                },
                # Semantic drift: paternity test -> filtered
                {
                    "source": "bocha",
                    "title": "上海个人亲子鉴定收费价格与司法鉴定流程",
                    "url": "https://dna.example.com/guide",
                    "snippet": "隐私亲子鉴定2000元起，DNA鉴定3天出报告。",
                    "published_at": "2026-12-14",
                    "engagement": 80,
                },
                # Semantic drift: online-school SaaS pricing -> filtered
                {
                    "source": "bocha",
                    "title": "知识付费系统哪家好？小鹅通收费标准与网校搭建报价",
                    "url": "https://saas.example.com/school",
                    "snippet": "对比多家网校软件与知识付费平台搭建费用，附SaaS年费明细。",
                    "published_at": "2026-12-14",
                    "engagement": 70,
                },
                # Completely off-topic item in same channel (rel == 0) -> filtered
                {
                    "source": "bocha",
                    "title": "冬季滑雪场雪板保养与护具选购基础指南",
                    "url": "https://ski.example.com/gear",
                    "snippet": "滑雪新手第一次买单板要注意板长和固定器硬度匹配。",
                    "published_at": "2026-12-14",
                    "engagement": 60,
                },
            ]),
            "tikhub_douyin": lambda: (True, [
                # Low-info hashtag-only Douyin item -> filtered
                {
                    "source": "douyin",
                    "title": "#创业 #副业 #搞钱 每天加油",
                    "url": "https://www.douyin.com/video/lowinfo01",
                    "snippet": "赞:5/评:0｜#创业 #副业 #搞钱 每天努力一点点",
                    "published_at": "2026-12-14",
                    "engagement": 5,
                },
                # Valid Douyin item with real https URL
                {
                    "source": "douyin",
                    "title": "个人IP私域获客诊断真实客单3980元怎么谈",
                    "url": "https://www.douyin.com/video/valid_dy_01",
                    "snippet": "赞:520/评:48｜实测个人IP私域诊断先收699元诊断费，再转3980元四周复盘转化率最高。",
                    "published_at": "2026-12-15",
                    "engagement": 664,
                },
            ]),
        }

        res = evidence_collector.collect_evidence_pack(
            stage=1,
            keywords=["自媒体个人IP", "私域获客诊断"],
            channel_runners=fake_runners,
        )
        items = res["items"]
        stats = res["stats"]

        # Exact accounting identity
        self.assertEqual(
            stats["total_raw"],
            stats["total_kept"] + stats["deduped"] + stats["ad_filtered"] + stats["truncated_by_cap"],
        )
        self.assertEqual(stats["total_raw"], 11)
        self.assertEqual(stats["deduped"], 1)
        self.assertEqual(stats["ad_filtered"], 6)
        self.assertEqual(stats["truncated_by_cap"], 1)
        self.assertEqual(stats["total_kept"], 3)

        # Kept items preserve exact clickable https:// URLs
        kept_urls = [it["url"] for it in items]
        self.assertIn("https://www.sohu.com/a/valid_01", kept_urls)
        self.assertIn("https://m.sohu.com/a/valid_02", kept_urls)
        self.assertIn("https://www.douyin.com/video/valid_dy_01", kept_urls)
        for u in kept_urls:
            self.assertTrue(u.startswith("https://"))

        # None of the polluted items remain
        joined = json.dumps(items, ensure_ascii=False)
        for bad in ("代理IP", "亲子鉴定", "小鹅通", "招商加盟", "滑雪场", "lowinfo01", "reprint_01"):
            self.assertNotIn(bad, joined)


class TestReportParserOneLineSummary(unittest.TestCase):
    """Verify report_parser extracts 1句话总结 and never emits legacy 3行排雷战报."""

    def test_extract_one_line_summary_explicit(self) -> None:
        md = """# 第 2 站报告

## 一、1 句话总结
> **1句话总结**：🟢 绿灯通过｜面向 5–15 年资深职场人的能力资产诊断切口清晰，先卖 699 元首单验证再放大。

## 二、细节
- 锁定切口：能力资产诊断 + 首单陪跑
"""
        summ = report_parser.extract_summary("tool1", md)
        self.assertEqual(summ["light"], "🟢 绿灯通过")
        self.assertIn("1 句话总结", summ["one_line_summary"])
        self.assertIn("能力资产诊断", summ["one_line_summary"])
        self.assertNotIn("排雷战报", summ["one_line_summary"])
        self.assertNotIn("battle_report", summ)

    def test_extract_one_line_summary_fallback(self) -> None:
        md = """# 工具 2 报告

> **总结论**：🟡 黄灯校准｜全职放量前需先解决交付标准化，月超 15 单建议引入轻合伙人。
"""
        summ = report_parser.extract_summary("tool2", md)
        self.assertEqual(summ["light"], "🟡 黄灯校准")
        self.assertIn("第 2 档", summ["one_line_summary"])
        self.assertIn("轻合伙人", summ["one_line_summary"])
        self.assertNotIn("排雷战报", summ["one_line_summary"])


class TestEvidencePackHTTPEndpoint(unittest.TestCase):
    """End-to-end HTTP tests against OpcToolsHandler for auth, validation, degradation, and per-stage quota."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._orig_data_dir = config.DATA_DIR
        self._orig_access_code = config.ACCESS_CODE
        self._orig_stage_limit = config.EVIDENCE_STAGE_LIMIT
        self._orig_unlimited = set(config.EVIDENCE_UNLIMITED_NICKNAMES)
        self._orig_sync = feishu_client.sync_roster_from_feishu
        self._orig_collect = evidence_collector.collect_evidence_pack

        config.DATA_DIR = Path(self._tmpdir.name)
        config.ACCESS_CODE = "test_camp_code_2026"
        config.EVIDENCE_STAGE_LIMIT = 5
        config.EVIDENCE_UNLIMITED_NICKNAMES = {"钟蔚"}
        db.init_db()
        db.replace_roster_cache([
            {
                "nickname": "测试船员A",
                "record_id": "rec_test_a",
                "batch_label": "实战1群",
                "w01_status": "达标",
                "w02_status": "未交",
                "feishu_unlock_raw": "",
                "feishu_extra_raw": "",
            },
            {
                "nickname": "钟蔚",
                "record_id": "rec_test_instructor",
                "batch_label": "讲师",
                "w01_status": "标杆",
                "w02_status": "达标",
                "feishu_unlock_raw": "VIP无限",
                "feishu_extra_raw": "",
            },
        ])
        feishu_client.sync_roster_from_feishu = lambda force=False: (1, None)

        self._srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.OpcToolsHandler)
        self._port = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()
        config.DATA_DIR = self._orig_data_dir
        config.ACCESS_CODE = self._orig_access_code
        config.EVIDENCE_STAGE_LIMIT = self._orig_stage_limit
        config.EVIDENCE_UNLIMITED_NICKNAMES = self._orig_unlimited
        feishu_client.sync_roster_from_feishu = self._orig_sync
        evidence_collector.collect_evidence_pack = self._orig_collect
        self._tmpdir.cleanup()

    def _post(self, path: str, payload: Any, raw_body: str = "") -> Tuple[int, Dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", self._port, timeout=10)
        body = raw_body if raw_body else json.dumps(payload, ensure_ascii=False)
        conn.request("POST", path, body=body.encode("utf-8"), headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8"))
        status = resp.status
        conn.close()
        return status, data

    def _make_success_collect(self, fail_channel: str = ""):
        def _fake_collect(stage: int, keywords: List[str], competitors=None, region: str = "", focus: str = "", **kwargs):
            runners = {
                "bocha": lambda: (True, [
                    {
                        "source": "bocha",
                        "title": "实采样本：%s 市场真实反馈" % keywords[0],
                        "url": "https://example.com/ev/1",
                        "snippet": "这是一条通过博查检索得到的高信噪比行业证据内容。",
                        "published_at": "2026-12-20",
                        "engagement": 20,
                    }
                ]),
                "tavily": lambda: (True, [
                    {
                        "source": "tavily",
                        "title": "Overseas benchmark for %s" % keywords[0],
                        "url": "https://example.org/ev/2",
                        "snippet": "Independent solo operators achieve stronger retention with fixed-scope offers.",
                        "published_at": "2026-12-19",
                        "engagement": 30,
                    }
                ]),
            }
            if fail_channel:
                def _boom():
                    raise TimeoutError("simulated upstream timeout with secret_key=SHOULD_NOT_LEAK")
                runners[fail_channel] = _boom
            return self._orig_collect(
                stage=stage,
                keywords=keywords,
                competitors=competitors,
                region=region,
                focus=focus,
                channel_runners=runners,
                query_source=kwargs.get("query_source", "manual"),
            )
        return _fake_collect

    def test_auth_failure_does_not_charge(self) -> None:
        # Wrong, empty, and whitespace-only access_code all return 401 INVALID_AUTH without charging
        for bad_code in ("wrong_code", "", "   ", "\t\r\n\u3000\u00a0 ", None, True, ["test_camp_code_2026"]):
            st, body = self._post("/opc/api/evidence-pack", {
                "nickname": "测试船员A",
                "access_code": bad_code,
                "stage": 1,
                "keywords": ["一人公司"],
            })
            self.assertEqual(st, 401, "Expected 401 for access_code=%r, got %s %r" % (bad_code, st, body))
            self.assertFalse(body["ok"])
            self.assertEqual(body["error_code"], "INVALID_AUTH")
            self.assertFalse(body["quota"]["charged"])

        # Wrong access_code fails with 401 BEFORE empty stage1_text/keywords param validation
        st_bad_empty, body_bad_empty = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "wrong_code",
            "stage": 1,
            "stage1_text": "",
            "keywords": [],
        })
        self.assertEqual(st_bad_empty, 401)
        self.assertEqual(body_bad_empty["error_code"], "INVALID_AUTH")
        self.assertFalse(body_bad_empty["quota"]["charged"])
        self.assertEqual(db.get_evidence_quota("测试船员A", 1)["used"], 0)

        # Nickname not in Feishu roster
        st2, body2 = self._post("/opc/api/evidence-pack", {
            "nickname": "陌生路人",
            "access_code": "test_camp_code_2026",
            "stage": 1,
            "keywords": ["一人公司"],
        })
        self.assertEqual(st2, 401)
        self.assertEqual(body2["error_code"], "INVALID_AUTH")
        self.assertFalse(body2["quota"]["charged"])

    def test_access_code_case_insensitive_and_whitespace_normalization(self) -> None:
        # Direct helper checks
        self.assertEqual(server.normalize_access_code(" \t\u3000\u00a0TeSt_Code\u00a0\u3000\n "), "test_code")
        self.assertEqual(server.normalize_access_code(" \t\u3000\u00a0 "), "")
        self.assertFalse(server.verify_access_code("", expected=""))
        self.assertFalse(server.verify_access_code(" \u3000 ", expected=" \u3000 "))
        self.assertFalse(server.verify_access_code("test_camp_code_2026", expected=" \u3000 "))

        evidence_collector.collect_evidence_pack = self._make_success_collect()

        # 1. Lowercase, uppercase, mixed case, and edge ASCII/tab/full-width/NBSP whitespace all succeed
        valid_variants = [
            "test_camp_code_2026",
            "TEST_CAMP_CODE_2026",
            "TeSt_CaMp_CoDe_2026",
            "  \tTEST_CAMP_CODE_2026\t  ",
            "\u3000TEST_CAMP_CODE_2026\u3000",
            "\u00a0 \u3000TeSt_CaMp_CoDe_2026\u3000 \u00a0\n",
        ]
        for idx, code_variant in enumerate(valid_variants):
            # Use whitelisted instructor nickname so we can verify >5 variants without hitting stage cap
            st, body = self._post("/opc/api/evidence-pack", {
                "nickname": "钟蔚",
                "access_code": code_variant,
                "stage": 1,
                "keywords": ["一人公司"],
            })
            self.assertEqual(st, 200, "Variant %d (%r) failed: %r" % (idx, code_variant, body))
            self.assertTrue(body["ok"])

        # 2. Valid uppercase + full-width space passes 401 auth and hits 400 INVALID_PARAMS (zero-side-effect check)
        st_zse, body_zse = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "\u3000TEST_CAMP_CODE_2026\u3000",
            "stage": 1,
            "stage1_text": "",
            "keywords": [],
        })
        self.assertEqual(st_zse, 400)
        self.assertFalse(body_zse["ok"])
        self.assertEqual(body_zse["error_code"], "INVALID_PARAMS")
        self.assertFalse(body_zse["quota"]["charged"])
        self.assertEqual(db.get_evidence_quota("测试船员A", 1)["used"], 0)

        # 3. Server-configured ACCESS_CODE containing uppercase + ASCII/full-width spaces normalizes cleanly
        config.ACCESS_CODE = " \u3000TeSt_CaMp_CoDe_2026\t\u00a0 "
        for code_variant in ("test_camp_code_2026", "TEST_CAMP_CODE_2026", "\u3000tEsT_cAmP_cOdE_2026\u3000"):
            st_cfg, body_cfg = self._post("/opc/api/evidence-pack", {
                "nickname": "钟蔚",
                "access_code": code_variant,
                "stage": 2,
                "keywords": ["一人公司"],
            })
            self.assertEqual(st_cfg, 200, "Expected 200 with mixed config.ACCESS_CODE for %r, got %s %r" % (code_variant, st_cfg, body_cfg))

        # 4. /opc-api/auth/login student login uses the exact same normalized verification
        for code_variant in ("test_camp_code_2026", "TEST_CAMP_CODE_2026", " \t\u3000TeSt_CaMp_CoDe_2026\u3000\u00a0 "):
            st_login, body_login = self._post("/opc-api/auth/login", {
                "mode": "student",
                "nickname": "测试船员A",
                "access_code": code_variant,
            })
            self.assertEqual(st_login, 200, "Expected 200 on /opc-api/auth/login for %r, got %s %r" % (code_variant, st_login, body_login))
            self.assertTrue(body_login["ok"])

        for bad_code in ("wrong_code", "", " \t\u3000\u00a0 "):
            st_bad_login, body_bad_login = self._post("/opc-api/auth/login", {
                "mode": "student",
                "nickname": "测试船员A",
                "access_code": bad_code,
            })
            self.assertEqual(st_bad_login, 403, "Expected 403 on /opc-api/auth/login for %r" % (bad_code,))
            self.assertFalse(body_bad_login["ok"])

        # 5. Empty/whitespace-only server ACCESS_CODE rejects all requests with 401
        config.ACCESS_CODE = " \u3000 "
        st_empty_srv, body_empty_srv = self._post("/opc/api/evidence-pack", {
            "nickname": "钟蔚",
            "access_code": " \u3000 ",
            "stage": 1,
            "keywords": ["一人公司"],
        })
        self.assertEqual(st_empty_srv, 401)
        self.assertEqual(body_empty_srv["error_code"], "INVALID_AUTH")
        self.assertFalse(body_empty_srv["quota"]["charged"])

    def test_param_validation_failure_does_not_charge(self) -> None:
        # Invalid JSON
        st0, b0 = self._post("/opc/api/evidence-pack", None, raw_body="{bad json")
        self.assertEqual(st0, 400)
        self.assertEqual(b0["error_code"], "INVALID_PARAMS")
        self.assertFalse(b0["quota"]["charged"])

        invalid_cases = [
            {"nickname": "测试船员A", "access_code": "test_camp_code_2026", "stage": 0, "keywords": ["a"]},
            {"nickname": "测试船员A", "access_code": "test_camp_code_2026", "stage": 4, "keywords": ["a"]},
            {"nickname": "测试船员A", "access_code": "test_camp_code_2026", "stage": True, "keywords": ["a"]},
            {"nickname": "测试船员A", "access_code": "test_camp_code_2026", "stage": 1, "keywords": []},
            {"nickname": "测试船员A", "access_code": "test_camp_code_2026", "stage": 1, "keywords": ["1", "2", "3", "4", "5", "6", "7"]},
            {"nickname": "", "access_code": "test_camp_code_2026", "stage": 1, "keywords": ["a"]},
        ]
        for case in invalid_cases:
            st, body = self._post("/opc/api/evidence-pack", case)
            self.assertEqual(st, 400, "Expected 400 for %r, got %s %r" % (case, st, body))
            self.assertFalse(body["ok"])
            self.assertEqual(body["error_code"], "INVALID_PARAMS")
            self.assertFalse(body["quota"]["charged"])

        self.assertEqual(db.get_evidence_quota("测试船员A", 1)["used"], 0)

    def test_single_channel_degradation_succeeds_and_charges_once(self) -> None:
        evidence_collector.collect_evidence_pack = self._make_success_collect(fail_channel="tikhub_xhs")
        st, body = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "test_camp_code_2026",
            "stage": 1,
            "keywords": "一人公司，能力诊断",
            "competitors": ["竞品甲"],
            "region": "全国",
            "focus": "首单验证",
        })
        self.assertEqual(st, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(re.fullmatch(r"ep_\d{8}_[a-f0-9]{6}", body["request_id"]))
        self.assertEqual(body["stage"], 1)
        self.assertEqual(body["stats"]["channels_failed"], ["tikhub_xhs"])
        self.assertEqual(body["stats"]["channels_ok"], ["bocha", "tavily"])
        self.assertGreaterEqual(body["stats"]["total_kept"], 2)
        self.assertEqual(body["quota"], {"stage": 1, "limit": 5, "used": 1, "remaining": 4, "charged": True})
        # Ensure zero leakage of secret/exception text
        dumped = json.dumps(body, ensure_ascii=False)
        self.assertNotIn("SHOULD_NOT_LEAK", dumped)
        self.assertNotIn("TimeoutError", dumped)
        self.assertIn("[E01]", body["evidence_md"])

    def test_all_channels_failed_returns_502_and_does_not_charge(self) -> None:
        def _all_fail(stage: int, keywords: List[str], **kwargs):
            return self._orig_collect(
                stage=stage,
                keywords=keywords,
                channel_runners={
                    "bocha": lambda: (False, []),
                    "tavily": lambda: (False, []),
                    "tikhub_xhs": lambda: (False, []),
                },
            )
        evidence_collector.collect_evidence_pack = _all_fail
        st, body = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "test_camp_code_2026",
            "stage": 1,
            "keywords": ["一人公司"],
        })
        self.assertEqual(st, 502)
        self.assertFalse(body["ok"])
        self.assertEqual(body["error_code"], "UPSTREAM_FAILED")
        self.assertEqual(body["quota"], {"stage": 1, "limit": 5, "used": 0, "remaining": 5, "charged": False})
        self.assertEqual(db.get_evidence_quota("测试船员A", 1)["used"], 0)

    def test_independent_stage_quotas_and_6th_triggers_429(self) -> None:
        call_counter = {"count": 0}
        inner = self._make_success_collect()

        def _counting_collect(*args, **kwargs):
            call_counter["count"] += 1
            return inner(*args, **kwargs)

        evidence_collector.collect_evidence_pack = _counting_collect

        # 5 successful calls on stage 1
        for i in range(1, 6):
            st, body = self._post("/opc/api/evidence-pack", {
                "nickname": "测试船员A",
                "access_code": "test_camp_code_2026",
                "stage": 1,
                "keywords": ["一人公司"],
            })
            self.assertEqual(st, 200)
            self.assertEqual(body["quota"]["used"], i)
            self.assertEqual(body["quota"]["remaining"], 5 - i)
            self.assertTrue(body["quota"]["charged"])

        self.assertEqual(call_counter["count"], 5)

        # 6th call on stage 1 -> 429 QUOTA_EXCEEDED without calling upstream!
        st6, body6 = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "test_camp_code_2026",
            "stage": 1,
            "keywords": ["一人公司"],
        })
        self.assertEqual(st6, 429)
        self.assertFalse(body6["ok"])
        self.assertEqual(body6["error_code"], "QUOTA_EXCEEDED")
        self.assertEqual(body6["quota"], {"stage": 1, "limit": 5, "used": 5, "remaining": 0, "charged": False})
        self.assertEqual(call_counter["count"], 5)  # Upstream was NOT invoked on 429

        # Stage 2 & Stage 3 remain completely independent (still have 5 each!)
        for other_stage in (2, 3):
            st_o, body_o = self._post("/opc/api/evidence-pack", {
                "nickname": "测试船员A",
                "access_code": "test_camp_code_2026",
                "stage": other_stage,
                "keywords": ["轻合伙人"],
            })
            self.assertEqual(st_o, 200)
            self.assertEqual(body_o["quota"], {"stage": other_stage, "limit": 5, "used": 1, "remaining": 4, "charged": True})

        # Verify legacy Dify entitlements are untouched
        ent = db.compute_entitlements("测试船员A", is_admin=False)
        self.assertEqual(ent["tools"]["tool1"]["used"], 0)
        self.assertEqual(ent["tools"]["tool1"]["remaining"], config.DEFAULT_QUOTA_PER_TOOL)

    def test_env_limit_override_and_internal_error_no_charge(self) -> None:
        config.EVIDENCE_STAGE_LIMIT = 2
        evidence_collector.collect_evidence_pack = self._make_success_collect()

        for expected_used in (1, 2):
            st, body = self._post("/opc/api/evidence-pack", {
                "nickname": "测试船员A",
                "access_code": "test_camp_code_2026",
                "stage": 2,
                "keywords": ["能力诊断"],
            })
            self.assertEqual(st, 200)
            self.assertEqual(body["quota"]["limit"], 2)
            self.assertEqual(body["quota"]["used"], expected_used)

        st3, body3 = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "test_camp_code_2026",
            "stage": 2,
            "keywords": ["能力诊断"],
        })
        self.assertEqual(st3, 429)
        self.assertEqual(body3["error_code"], "QUOTA_EXCEEDED")

        # Internal exception on stage 3 -> 500 INTERNAL_ERROR, charged=False, no traceback leak
        def _crash(*args, **kwargs):
            raise RuntimeError("secret_token=XYZ_INTERNAL_CRASH")

        evidence_collector.collect_evidence_pack = _crash
        st5, body5 = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "test_camp_code_2026",
            "stage": 3,
            "keywords": ["组织跃迁"],
        })
        self.assertEqual(st5, 500)
        self.assertEqual(body5["error_code"], "INTERNAL_ERROR")
        self.assertFalse(body5["quota"]["charged"])
        self.assertEqual(body5["quota"]["used"], 0)
        self.assertNotIn("XYZ_INTERNAL_CRASH", json.dumps(body5, ensure_ascii=False))

    def test_stage1_text_auto_split_hybrid_and_backward_compat(self) -> None:
        evidence_collector.collect_evidence_pack = self._make_success_collect()

        # 1. Both stage1_text and keywords missing -> 400 INVALID_PARAMS, charged=False
        st0, b0 = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "test_camp_code_2026",
            "stage": 1,
            "stage1_text": "   ",
            "keywords": [],
        })
        self.assertEqual(st0, 400)
        self.assertEqual(b0["error_code"], "INVALID_PARAMS")
        self.assertFalse(b0["quota"]["charged"])

        # 2. stage1_text only -> 200 OK, auto_split, redlines & drift words excluded
        sample_3p = (
            "【模块1】我的红点是【作品型】，下限【1】，上限【2】，"
            "我绝不能踩的硬红线是【不做代运营、不接对赌、排除低价外包】。\n"
            "【模块2】我的核心通用能力是【营养配餐与体重管理】，我要避开的能力负债是【货盘分销、软件研发】。\n"
            "【模块3】基于以上，我有意向且有真实需求的方向是："
            "1. 给上班族做一人公司副业咨询；"
            "2. 给上海产后妈妈做居家减脂餐规划与陪跑；"
            "最终我先选择【_2__】方向，作为接下来预判和商业模式验证的投入方向。"
        )
        st1, b1 = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "test_camp_code_2026",
            "stage": 1,
            "stage1_text": sample_3p,
        })
        self.assertEqual(st1, 200)
        self.assertTrue(b1["ok"])
        eq = b1.get("extracted_query") or {}
        self.assertEqual(eq.get("source"), "auto_split")
        self.assertGreaterEqual(len(eq.get("keywords") or []), 3)
        self.assertEqual(eq.get("region"), "上海")
        kw_blob = " ".join(eq.get("keywords") or [])
        self.assertIn("减脂餐", kw_blob)
        for forbidden in ("代运营", "对赌", "低价外包", "货盘", "软件研发", "一人公司", "陪跑", "公司法"):
            self.assertNotIn(forbidden, kw_blob)
        self.assertIn("自动拆解检索词", b1["evidence_md"])

        # 3. Hybrid: both stage1_text and manual keywords -> keeps manual keywords, backfills region
        st2, b2 = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "test_camp_code_2026",
            "stage": 2,
            "stage1_text": sample_3p,
            "keywords": ["产后减脂餐 报价", "月子餐 竞品"],
        })
        self.assertEqual(st2, 200)
        eq2 = b2.get("extracted_query") or {}
        self.assertEqual(eq2.get("source"), "hybrid")
        self.assertEqual(eq2.get("keywords"), ["产后减脂餐 报价", "月子餐 竞品"])
        self.assertEqual(eq2.get("region"), "上海")

        # 4. Manual only (legacy Agent Skill fetch_evidence.py compatibility) -> source == manual
        st3, b3 = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "test_camp_code_2026",
            "stage": 3,
            "keywords": ["体重管理 行业趋势"],
        })
        self.assertEqual(st3, 200)
        eq3 = b3.get("extracted_query") or {}
        self.assertEqual(eq3.get("source"), "manual")
        self.assertEqual(eq3.get("keywords"), ["体重管理 行业趋势"])

    def test_unlimited_whitelist_bypass_and_regular_student_still_capped(self) -> None:
        evidence_collector.collect_evidence_pack = self._make_success_collect()

        # 1. Whitelisted instructor account still requires valid access_code (401 on wrong passcode)
        st_bad, b_bad = self._post("/opc/api/evidence-pack", {
            "nickname": "钟蔚",
            "access_code": "wrong_code",
            "stage": 1,
            "keywords": ["一人公司"],
        })
        self.assertEqual(st_bad, 401)
        self.assertEqual(b_bad["error_code"], "INVALID_AUTH")

        # 2. Whitelisted account succeeds 6 consecutive times (past limit=5) with clean unlimited quota (no 6/5)
        for i in range(1, 7):
            st, body = self._post("/opc/api/evidence-pack", {
                "nickname": "钟蔚",
                "access_code": "test_camp_code_2026",
                "stage": 1,
                "keywords": ["一人公司"],
            })
            self.assertEqual(st, 200, "Whitelisted call %d failed: %r" % (i, body))
            self.assertTrue(body["ok"])
            self.assertTrue(body["quota"].get("unlimited"))
            self.assertIsNone(body["quota"].get("limit"))
            self.assertIsNone(body["quota"].get("remaining"))
            self.assertEqual(body["quota"]["used"], i)
            self.assertTrue(body["quota"]["charged"])
            self.assertIn("不限次", body["quota"].get("display_text", ""))
            self.assertIn(str(i), body["quota"].get("display_text", ""))
            self.assertNotIn("/5", body["quota"].get("display_text", ""))

        # 2b. Whitelisted account hitting upstream 502 error returns clean unlimited quota without crashing
        orig_fn = evidence_collector.collect_evidence_pack
        try:
            evidence_collector.collect_evidence_pack = lambda **kwargs: self._orig_collect(
                stage=kwargs["stage"],
                keywords=kwargs["keywords"],
                channel_runners={"bocha": lambda: (False, [])},
            )
            st_err, body_err = self._post("/opc/api/evidence-pack", {
                "nickname": "钟蔚",
                "access_code": "test_camp_code_2026",
                "stage": 1,
                "keywords": ["一人公司"],
            })
            self.assertEqual(st_err, 502)
            self.assertFalse(body_err["ok"])
            self.assertTrue(body_err["quota"].get("unlimited"))
            self.assertIsNone(body_err["quota"].get("limit"))
            self.assertIsNone(body_err["quota"].get("remaining"))
            self.assertFalse(body_err["quota"].get("charged"))
            self.assertIn("不限次", body_err["quota"].get("display_text", ""))
        finally:
            evidence_collector.collect_evidence_pack = orig_fn

        # 3. Non-whitelisted regular student is STILL strictly capped at 5 (6th -> 429 QUOTA_EXCEEDED)
        for i in range(1, 6):
            st_r, body_r = self._post("/opc/api/evidence-pack", {
                "nickname": "测试船员A",
                "access_code": "test_camp_code_2026",
                "stage": 1,
                "keywords": ["一人公司"],
            })
            self.assertEqual(st_r, 200)
            self.assertFalse(body_r["quota"].get("unlimited", False))

        st6, body6 = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "test_camp_code_2026",
            "stage": 1,
            "keywords": ["一人公司"],
        })
        self.assertEqual(st6, 429)
        self.assertEqual(body6["error_code"], "QUOTA_EXCEEDED")
        self.assertFalse(body6["quota"].get("unlimited", False))

        # 4. Empty whitelist disables bypass cleanly
        config.EVIDENCE_UNLIMITED_NICKNAMES = set()
        st7, body7 = self._post("/opc/api/evidence-pack", {
            "nickname": "钟蔚",
            "access_code": "test_camp_code_2026",
            "stage": 1,
            "keywords": ["一人公司"],
        })
        self.assertEqual(st7, 429)
        self.assertEqual(body7["error_code"], "QUOTA_EXCEEDED")

    def test_no_result_caching_consecutive_identical_requests_run_fresh(self) -> None:
        call_counter = {"count": 0}
        inner = self._make_success_collect()

        def _counting_collect(*args, **kwargs):
            call_counter["count"] += 1
            return inner(*args, **kwargs)

        evidence_collector.collect_evidence_pack = _counting_collect

        sample_text = "【模块3】最终我先选择【企业资金体检】方向。"
        st1, b1 = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "test_camp_code_2026",
            "stage": 1,
            "stage1_text": sample_text,
        })
        st2, b2 = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "test_camp_code_2026",
            "stage": 1,
            "stage1_text": sample_text,
        })
        self.assertEqual(st1, 200)
        self.assertEqual(st2, 200)
        self.assertEqual(call_counter["count"], 2)
        self.assertNotEqual(b1["request_id"], b2["request_id"])


class TestQuerySplitter(unittest.TestCase):
    """Unit tests for query_splitter anti-drift, redline exclusion, and stage differentiation."""

    def test_stage_differentiation_and_anti_drift(self) -> None:
        text = (
            "【模块1】OPC 一人公司商业模式探索，硬红线【不做代运营，拒绝刷单】。\n"
            "【模块3】最终我先选择【给中小制造企业做生产流程数字化梳理】方向。竞品：黑湖科技、简道云。"
        )
        r1 = query_splitter.split_stage1_deterministic(text, stage=1)
        r2 = query_splitter.split_stage1_deterministic(text, stage=2)
        r3 = query_splitter.split_stage1_deterministic(text, stage=3)

        self.assertNotEqual(r1["keywords"], r2["keywords"])
        self.assertNotEqual(r2["keywords"], r3["keywords"])
        self.assertEqual(r1["competitors"], ["黑湖科技", "简道云"])
        self.assertTrue(any("痛点" in k or "价格" in k for k in r1["keywords"]))
        self.assertTrue(any("竞品" in k or "报价" in k or "获客" in k for k in r2["keywords"]))
        self.assertTrue(any("行业趋势" in k or "AI替代" in k or "市场规模" in k for k in r3["keywords"]))
        for r in (r1, r2, r3):
            joined = " ".join(r["keywords"])
            for bad in ("一人公司", "OPC", "代运营", "刷单", "公司法", "工商注册", "审计", "陪跑"):
                self.assertNotIn(bad, joined)
            for kw in r["keywords"]:
                self.assertLessEqual(len(kw), 16)

    def test_layer2_dirty_word_purification_and_semantic_disambiguation(self) -> None:
        # 1. Self-coined book title + M2 vague description + M1 generic asset
        case_story = (
            "【模块1】核心资产是【个人品牌与IP】，硬红线是【不卖人情】。\n"
            "【模块2】擅长解决【杂乱现状根据结果贴合实际落地】，核心通用能力是【把复杂事做成标准件】。\n"
            "【模块3】有意向且有真实需求的方向是：1. 《家书集》长者人生故事整理服务（机构增值服务化）；最终我先选择【1】方向。"
        )
        r_story = query_splitter.split_stage1_deterministic(case_story, stage=1)
        j_story = " ".join(r_story["keywords"])
        self.assertIn("长者人生故事", j_story)
        for bad in ("家书集", "杂乱现状", "个人品牌", "增值服务化", "不卖人情"):
            self.assertNotIn(bad, j_story)

        # 2. Cashflow checkup: strips 个人版 prefix & M2 信息乱 / 风险看不清时 noise
        case_cash = (
            "【模块2】擅长解决【信息乱、风险看不清时，一次接触讲透处境的线上诊断力】，"
            "能力负债是【融资撮合执行】。\n"
            "【模块3】最终我先选择【个人版企业资金体检（一次性报告+线上解读，不碰融资撮合）】方向。"
        )
        r_cash = query_splitter.split_stage1_deterministic(case_cash, stage=1)
        j_cash = " ".join(r_cash["keywords"])
        self.assertIn("企业资金体检", j_cash)
        for bad in ("个人版", "信息乱", "风险看不清", "融资撮合", "一次性报告"):
            self.assertNotIn(bad, j_cash)

        # 3. Hardware knowledge-payment -> avoids bare 知识付费 / 网校软件报价 drift
        case_hw = (
            "【模块2】擅长解决【信息多、判断少，把散乱材料理成能拍板的结构】，"
            "核心能力是【十年硬件一线PM方法论】。\n"
            "【模块3】最终我先选择【硬件产品知识付费（目标：硬件PM里的一堂）】方向。"
        )
        r_hw = query_splitter.split_stage1_deterministic(case_hw, stage=2)
        j_hw = " ".join(r_hw["keywords"])
        self.assertIn("硬件产品", j_hw)
        self.assertTrue(any("硬件产品经理" in k or "课程培训" in k for k in r_hw["keywords"]))
        for bad in ("信息多", "判断少", "知识付费", "散乱材料"):
            self.assertNotIn(bad, j_hw)

        # 4. Personal IP disambiguation -> avoids bare 个人IP / 代理IP / 亲子鉴定 drift
        case_ip_short = "【模块3】最终我先选择【个人IP诊断】方向。"
        r_ip = query_splitter.split_stage1_deterministic(case_ip_short, stage=1)
        self.assertGreaterEqual(len(r_ip["keywords"]), 3)
        for kw in r_ip["keywords"]:
            self.assertIn("自媒体个人IP", kw)
            self.assertLessEqual(len(kw), 16)

        # 5. Niche hobby -> avoids bare generic 体验课 standalone query
        case_hobby = "【模块3】最终我先选择【给小众兴趣入坑新手做低成本试错体验规划】方向。"
        r_hobby = query_splitter.split_stage1_deterministic(case_hobby, stage=1)
        self.assertNotIn("体验课", r_hobby["keywords"])
        self.assertTrue(all("小众兴趣" in k for k in r_hobby["keywords"]))

    def test_six_industry_matrix_3p_and_yaml_handoff_all_stages(self) -> None:
        """6-industry regression matrix (C02/C05 + 4 unfamiliar industries) across 3p, raw YAML & stages 1/2/3."""
        matrix = [
            (
                "C02_hardware_pm",
                "training_education",
                False,
                "硬件产品",
                None,
                "【模块1】硬红线【不做代运营、不碰融资撮合】。\n"
                "【模块2】核心通用能力【十年硬件一线PM方法论】。\n"
                "【模块3】最终我先选择【硬件产品知识付费（目标：硬件PM里的一堂）】方向。",
                "## 工具 2 交接底料包\n```yaml\n"
                "from_stage: 2\n"
                "business_direction: \"硬件产品知识付费（面向硬件决策层的1对多作业定标实战营与企业评审工作坊）\"\n"
                "target_audience: \"3-10年智能硬件产品经理、研发负责人与硬件创业公司一号位\"\n"
                "core_offer: \"299元硬件立项诊断 + 3980元硬件PM立项与量产决策实战营\"\n"
                "handoff_metrics:\n  lower_stage_num: 1\n  upper_stage_num: 6\n  price_cny: 3980\n```",
            ),
            (
                "C05_elder_memoir",
                "lifestyle_emotional",
                False,
                "长者人生故事",
                None,
                "【模块1】硬红线【不卖人情、不接低价外包】。\n"
                "【模块2】擅长解决【帮长辈把零散人生记忆整理成可传承的作品】。\n"
                "【模块3】最终我先选择【《家书集》长者人生故事整理服务（老人回忆录）】方向。",
                "```yaml\n"
                "from_stage: 2\n"
                "business_direction: \"长者人生故事整理服务（老人回忆录与家庭口述史）\"\n"
                "target_audience: \"一二线城市35-55岁孝顺成年子女与中高端养老机构\"\n"
                "core_offer: \"1980元访谈大纲 + 6800元老人回忆录精装成书\"\n"
                "handoff_metrics:\n  price_cny: 6800\n```",
            ),
            (
                "unfamiliar_pet_funeral",
                "lifestyle_emotional",
                False,
                "宠物善终",
                None,
                "【模块1】硬红线【不卖活体宠物、不接低价团购】。\n"
                "【模块3】最终我先选择【给成都中高端养宠家庭做宠物善终告别仪式策划与骨灰晶石纪念定制】方向。",
                "```yaml\n"
                "from_stage: 2\n"
                "business_direction: \"同城宠物善终告别仪式策划与骨灰晶石纪念定制（宠物殡葬与骨灰纪念品定制）\"\n"
                "target_audience: \"成都中高端养宠家庭、把宠物当家人的25-45岁白领\"\n"
                "core_offer: \"880-3980元宠物善终告别仪式策划+骨灰晶石纪念定制，24小时上门接送\"\n"
                "handoff_metrics:\n  price_cny: 1980\n```",
            ),
            (
                "unfamiliar_amazon_visual",
                "ecommerce_creative",
                False,
                "亚马逊",
                "A+",
                "【模块1】硬红线【不做店铺代运营、不接刷单】。\n"
                "【模块3】最终我先选择【给深圳跨境亚马逊品牌出海卖家做A+页面视觉设计与详情页转化优化】方向。",
                "```yaml\n"
                "from_stage: 2\n"
                "business_direction: \"跨境亚马逊视觉设计与详情页转化优化（独立站与A+页面视觉外包）\"\n"
                "target_audience: \"年营收500万-3000万的深圳及珠三角亚马逊品牌出海卖家老板\"\n"
                "core_offer: \"3800元单品A+页面视觉诊断重构 + 12800元全套主图详情页A+视觉升级包\"\n"
                "handoff_metrics:\n  price_cny: 3800\n```",
            ),
            (
                "unfamiliar_pelvic_rehab",
                "health_rehab_local",
                False,
                "盆底肌康复",
                None,
                "【模块1】硬红线【不卖三无保健品、不做医疗诊断】。\n"
                "【模块3】最终我先选择【给一二线城市产后宝妈做产后盆底肌康复评估与居家训练指导】方向。",
                "```yaml\n"
                "from_stage: 2\n"
                "business_direction: \"产后盆底肌康复评估与居家训练指导（产后修复与核心重建）\"\n"
                "target_audience: \"产后3个月-3年有漏尿与腹直肌分离困扰的一二线宝妈\"\n"
                "core_offer: \"299元产后盆底肌评估 + 2980元8周居家康复训练指导\"\n"
                "handoff_metrics:\n  price_cny: 2980\n```",
            ),
            (
                "unfamiliar_youth_posture",
                "health_rehab_local",
                False,
                "脊柱侧弯",
                None,
                "【模块1】硬红线【不卖智商税矫姿带】。\n"
                "【模块3】最终我先选择【给焦虑孩子含胸驼背与近视的中小学生家长做青少年脊柱侧弯与体态矫正评估训练】方向。",
                "```yaml\n"
                "from_stage: 2\n"
                "business_direction: \"青少年脊柱侧弯与体态矫正评估训练（少儿体态康复工作室）\"\n"
                "target_audience: \"焦虑孩子含胸驼背、高低肩与脊柱侧弯的6-16岁中小学生家长\"\n"
                "core_offer: \"199元体态筛查评估 + 4800元12次青少年体态矫正训练课\"\n"
                "handoff_metrics:\n  price_cny: 4800\n```",
            ),
        ]

        garbage_tokens = (
            "yaml", "yml", "from_stage", "from stage", "交接底料", "锁定切口",
            "business_direction", "target_audience", "core_offer",
            "成都中高端养宠家", "盆底肌康复评估与居",
        )

        for name, exp_arch, exp_low2c, must_have, must_keep_token, text_3p, text_yaml in matrix:
            for fmt_label, raw_input in (("3p", text_3p), ("yaml", text_yaml)):
                for st in (1, 2, 3):
                    r_a = query_splitter.split_stage1_text(raw_input, stage=st)
                    r_b = query_splitter.split_stage1_text(raw_input, stage=st)
                    # 100% deterministic across repeated calls
                    self.assertEqual(r_a, r_b, "%s/%s/stage=%d not deterministic" % (name, fmt_label, st))

                    kws = r_a["keywords"]
                    joined_kws = " ".join(kws)
                    self.assertGreaterEqual(len(kws), 3, "%s/%s/s%d too few kws: %r" % (name, fmt_label, st, kws))
                    self.assertIn(must_have, joined_kws, "%s/%s/s%d missing %s in %r" % (name, fmt_label, st, must_have, kws))
                    if must_keep_token:
                        self.assertIn(must_keep_token, joined_kws, "%s/%s/s%d broke token %s: %r" % (name, fmt_label, st, must_keep_token, kws))

                    # Zero YAML/template garbage or broken half-words or orphan leading 元
                    low_blob = (joined_kws + " " + r_a.get("track_entity", "") + " " + r_a.get("audience", "")).lower()
                    for bad in garbage_tokens:
                        self.assertNotIn(bad.lower(), low_blob, "%s/%s/s%d leaked %r in %r" % (name, fmt_label, st, bad, low_blob))
                    for kw in kws:
                        self.assertFalse(kw.startswith("元"), "%s/%s/s%d orphan 元 prefix: %r" % (name, fmt_label, st, kw))
                        self.assertFalse(kw.startswith("境亚马逊"), "%s/%s/s%d broken 跨境: %r" % (name, fmt_label, st, kw))

                    # Stage suffix fidelity
                    if st == 1:
                        self.assertTrue(any("痛点" in k or "避坑" in k for k in kws), "%s/%s s1 missing 痛点/避坑: %r" % (name, fmt_label, kws))
                        self.assertTrue(any("收费" in k or "价格" in k for k in kws), "%s/%s s1 missing 收费/价格: %r" % (name, fmt_label, kws))
                    elif st == 2:
                        self.assertTrue(any("竞品" in k or "报价" in k for k in kws), "%s/%s s2 missing 竞品/报价: %r" % (name, fmt_label, kws))
                        self.assertTrue(any("获客" in k or "交付" in k for k in kws), "%s/%s s2 missing 获客/交付: %r" % (name, fmt_label, kws))
                    elif st == 3:
                        self.assertTrue(any("AI替代" in k for k in kws), "%s/%s s3 dropped AI替代: %r" % (name, fmt_label, kws))
                        self.assertTrue(any("天花板" in k for k in kws), "%s/%s s3 dropped 天花板: %r" % (name, fmt_label, kws))

                    # Structured entity & wave2_queries contract
                    self.assertEqual(r_a["archetype"], exp_arch, "%s/%s/s%d wrong archetype" % (name, fmt_label, st))
                    self.assertEqual(r_a["is_low_ticket_2c"], exp_low2c)
                    w2 = r_a["wave2_queries"]
                    self.assertEqual(w2["stage"], st)
                    self.assertEqual(w2["schema_version"], "1.0")
                    self.assertEqual(w2["archetype"], exp_arch)
                    self.assertTrue(w2["anchor"])
                    if st == 1:
                        self.assertEqual(w2["queries"], [])
                    else:
                        self.assertEqual([q["id"] for q in w2["queries"]], ["W2-1", "W2-2", "W2-3"])
                        for q in w2["queries"]:
                            self.assertTrue(q["label"])
                            self.assertTrue(q["query"])
                            self.assertNotIn("yaml", q["query"].lower())
                        if st == 2:
                            self.assertIn("免费替代", w2["queries"][0]["query"])
                        elif st == 3:
                            self.assertIn("市场规模", w2["queries"][0]["query"])
                            self.assertIn("500万", w2["queries"][2]["query"])

    def test_chinese_handoff_low_ticket_2c_and_llm_does_not_preempt_deterministic(self) -> None:
        cn_handoff = (
            "【交接底料】\n"
            "锁定切口：小众兴趣入坑试错规划\n"
            "目标买单人：准备入坑户外露营或手冲咖啡的都市新手\n"
            "核心交付：199元避坑清单 + 499元1对1装备选型试错规划"
        )
        orig_try_llm = query_splitter._try_llm_split
        llm_called = {"count": 0}

        def _spy_llm(text: str, stage: int):
            llm_called["count"] += 1
            return None

        query_splitter._try_llm_split = _spy_llm
        try:
            r2 = query_splitter.split_stage1_text(cn_handoff, stage=2)
            self.assertEqual(llm_called["count"], 0, "LLM must NOT preempt confident deterministic extraction")
            self.assertTrue(r2["is_low_ticket_2c"])
            self.assertTrue(r2["wave2_queries"]["is_low_ticket_2c"])
            self.assertIn("免费攻略", r2["wave2_queries"]["queries"][0]["query"])
            self.assertNotIn("交接底料", " ".join(r2["keywords"]))
            self.assertNotIn("锁定切口", " ".join(r2["keywords"]))
        finally:
            query_splitter._try_llm_split = orig_try_llm


class TestBochaCleanQueriesAndWideBalancedPool(unittest.TestCase):
    """Verify Bocha/Tavily query cleanliness, 36-item balanced pool, anti-domination, and strict 6-key items."""

    def test_bocha_and_tavily_queries_have_no_focus_prefix_pollution(self) -> None:
        txt = (
            "```yaml\n"
            "from_stage: 2\n"
            "business_direction: \"同城宠物善终告别仪式策划与骨灰晶石纪念定制（宠物殡葬与骨灰纪念品定制）\"\n"
            "target_audience: \"成都中高端养宠家庭\"\n"
            "core_offer: \"880-3980元宠物善终告别仪式策划+骨灰晶石纪念定制\"\n"
            "```"
        )
        for st in (1, 2, 3):
            sp = query_splitter.split_stage1_text(txt, stage=st)
            qu = evidence_collector.build_queries_used(
                stage=st,
                keywords=sp["keywords"],
                competitors=sp["competitors"],
                region=sp["region"],
                focus=sp["focus"],
                track_entity=sp["track_entity"],
            )
            self.assertEqual(set(qu.keys()), {"bocha", "tavily", "xiaohongshu", "douyin", "wechat"})
            self.assertGreaterEqual(len(qu["bocha"]), 2)
            for bq in qu["bocha"]:
                self.assertNotIn("主方向：", bq)
                self.assertNotIn("｜聚焦：", bq)
            self.assertNotIn("主方向：", qu["tavily"])
            self.assertNotIn("｜聚焦：", qu["tavily"])
            angle1, angle2 = evidence_collector.STAGE_ANGLES[st]
            self.assertIn(angle1, qu["bocha"][0])
            self.assertIn(angle2, qu["bocha"][1])

    def test_wide_36_item_balanced_pool_and_anti_domination(self) -> None:
        self.assertGreaterEqual(evidence_collector.MAX_TOTAL_ITEMS, 30)
        self.assertLessEqual(evidence_collector.MAX_TOTAL_ITEMS, 40)

        def _make_items(source: str, count: int, domain_prefix: str, seed_offset: int = 0) -> List[Dict[str, Any]]:
            angles_by_source = {
                "bocha": ("行业白皮书数据", "财报拆解", "政策监管口径", "门店坪效测算"),
                "xiaohongshu": ("铲屎官真实避坑笔记", "火化全流程实拍体验", "纪念品定制晒单反馈", "本地口碑踩雷吐槽"),
                "wechat": ("创始人一线经营复盘", "供应链成本结构长文", "区域龙头盈利模型深度分析", "团队分润制度案例"),
                "douyin": ("入殓师日常实录报价", "同城探店团购价格对比", "夜间急单真实服务流程", "宠物告别室环境测评"),
                "tavily": (
                    "Overseas pet cremation market report",
                    "North America pet memorial pricing tier",
                    "Japan pet funeral chain unit economics",
                    "Global pet bereavement service trends",
                    "UK aquamation eco pet burial regulation",
                    "European pet urn craftsmanship margin",
                    "Australia mobile pet euthanasia referral",
                    "Singapore urban pet hospice customer survey",
                    "Korea luxury pet columbarium franchise study",
                    "Canada veterinary hospice partnership model",
                ),
            }
            cities = ("成都", "杭州", "上海", "北京", "深圳", "广州", "武汉", "南京", "苏州", "重庆", "西安", "长沙", "厦门", "青岛", "宁波", "合肥", "郑州", "天津", "大连", "昆明")
            subtopics = (
                "单独火化炉实时监控", "骨灰晶石烧制质检", "冷藏车上门接送合规", "告别厅鲜花布置司仪",
                "环保尾气审批门槛", "宠物医院转介绍分成", "深夜急单附加费标准", "毛发吊坠爪印泥复购",
                "高客单套餐成交话术", "单店房租耗材账本", "点评差评退费纠纷", "异业诊所返佣结算",
                "无害化资质挂靠风险", "连锁单店年营收测算", "入殓师技能培训避坑", "安乐死衔接隐私流程",
                "骨灰坛供应链拿货价", "社区口碑老带新激励", "周末高峰轻合伙人排班", "新一线渗透率调研",
                "尾气净化设备折旧期", "定制纪念相册外包价", "情绪边界拒单话术", "同城团购拉升转化率",
                "跨区接送里程计费", "冬夏淡旺季单量储备", "直营联营毛利率对比", "树葬花葬合规替代",
                "海外骨灰钻石代工期", "郊区院落选址租金比", "纪念日回访文创复购", "备用火化炉冗余配置",
                "核心入殓师防飞单机制", "小程序定金锁单防爽约", "多城市客单价横向对标",
            )
            src_angles = angles_by_source.get(source, ("深度调研",))
            out = []
            for i in range(count):
                idx = i + seed_offset
                city = cities[idx % len(cities)]
                sub = subtopics[i % len(subtopics)]
                ang = src_angles[i % len(src_angles)]
                if source == "tavily":
                    title = "Pet funeral %s benchmark #%02d (%s)" % (ang, i + 1, sub)
                    snippet = "Global pet memorial & 宠物善终 study #%02d covering %s in %s with pricing %d USD and retention metrics." % (
                        i + 1, ang, city, 180 + i * 45
                    )
                else:
                    title = "%s｜%s：%s（%s样本%02d）" % (city, ang, sub, source, i + 1)
                    snippet = "在%s开展宠物善终「%s」专项调研（%s第%02d例），实测收费%d元，拆解%s核心细节与真实复盘。" % (
                        city, sub, ang, i + 1, 880 + idx * 73, source
                    )
                out.append({
                    "source": source,
                    "title": title,
                    "url": "https://site%02d.%s.example.com/article/%d" % (i + 1, domain_prefix, i + 1),
                    "snippet": snippet,
                    "published_at": "2026-12-%02d" % ((i % 20) + 1),
                    "engagement": 100 + (count - i) * 5,
                })
            return out

        # 1. All 5 channels rich -> reaches default MAX_TOTAL_ITEMS (36) with balanced per-channel distribution
        rich_runners = {
            "bocha": lambda: (True, _make_items("bocha", 22, "bocha", seed_offset=0)),
            "tikhub_xhs": lambda: (True, _make_items("xiaohongshu", 15, "xhs", seed_offset=3)),
            "tikhub_wechat": lambda: (True, _make_items("wechat", 12, "wx", seed_offset=7)),
            "tikhub_douyin": lambda: (True, _make_items("douyin", 12, "dy", seed_offset=11)),
            "tavily": lambda: (True, _make_items("tavily", 10, "tv", seed_offset=15)),
        }
        res = evidence_collector.collect_evidence_pack(
            stage=2,
            keywords=["宠物善终", "宠物殡葬"],
            channel_runners=rich_runners,
        )
        items = res["items"]
        stats = res["stats"]
        self.assertEqual(stats["max_items_cap"], 36)
        self.assertEqual(stats["total_kept"], 36)
        self.assertEqual(len(items), 36)
        self.assertEqual(sum(stats["source_distribution"].values()), 36)
        self.assertEqual(stats["source_distribution"], {
            "bocha": 10,
            "xiaohongshu": 8,
            "wechat": 7,
            "douyin": 6,
            "tavily": 5,
        })
        self.assertEqual(
            stats["total_raw"],
            stats["total_kept"] + stats["deduped"] + stats["ad_filtered"] + stats["truncated_by_cap"],
        )
        for idx, it in enumerate(items, 1):
            self.assertEqual(it["id"], "E%02d" % idx)
            self.assertEqual(set(it.keys()), {"id", "source", "title", "url", "snippet", "published_at"})

        # 2. Anti-domination when Bocha floods 35 items and 3 channels are thin/failed
        skewed_runners = {
            "bocha": lambda: (True, _make_items("bocha", 35, "skewbocha")),
            "tikhub_xhs": lambda: (True, _make_items("xiaohongshu", 14, "skewxhs")),
            "tikhub_wechat": lambda: (True, _make_items("wechat", 3, "skewwx")),
            "tikhub_douyin": lambda: (False, []),
            "tavily": lambda: (False, []),
        }
        res_skew = evidence_collector.collect_evidence_pack(
            stage=3,
            keywords=["宠物善终"],
            channel_runners=skewed_runners,
        )
        s_skew = res_skew["stats"]
        dist = s_skew["source_distribution"]
        # Bocha hard-capped at <= 14 (~39% of 36), XHS hard-capped at <= 11 (~31% of 36), never monopolizes pool
        self.assertLessEqual(dist.get("bocha", 0), 14)
        self.assertLessEqual(dist.get("xiaohongshu", 0), 11)
        self.assertEqual(dist.get("wechat", 0), 3)
        self.assertEqual(sum(dist.values()), s_skew["total_kept"])
        self.assertEqual(
            s_skew["total_raw"],
            s_skew["total_kept"] + s_skew["deduped"] + s_skew["ad_filtered"] + s_skew["truncated_by_cap"],
        )


class TestEvidencePackPlanAContractHTTP(TestEvidencePackHTTPEndpoint):
    """End-to-end HTTP checks for Plan A wave2_queries, extracted_query additions, topic fallback, and backward compat."""

    def test_wave2_queries_extracted_query_and_topic_fallback_across_modes(self) -> None:
        evidence_collector.collect_evidence_pack = self._make_success_collect()

        # 1. topic fallback when stage1_text is omitted -> auto_split + full wave2_queries + queries_used
        st1, b1 = self._post("/opc/api/evidence-pack", {
            "nickname": "钟蔚",
            "access_code": "test_camp_code_2026",
            "stage": 3,
            "topic": "给成都中高端养宠家庭做宠物善终告别仪式策划与骨灰晶石纪念定制",
        })
        self.assertEqual(st1, 200)
        self.assertTrue(b1["ok"])
        for legacy_key in ("ok", "request_id", "stage", "evidence_md", "items", "stats", "quota", "extracted_query", "wave2_queries"):
            self.assertIn(legacy_key, b1)
        eq1 = b1["extracted_query"]
        self.assertEqual(eq1["source"], "auto_split")
        for eq_key in ("source", "keywords", "competitors", "region", "focus", "queries_used", "track_entity", "archetype"):
            self.assertIn(eq_key, eq1)
        self.assertEqual(eq1["track_entity"], "宠物善终")
        self.assertEqual(eq1["archetype"], "lifestyle_emotional")
        self.assertEqual(eq1["region"], "成都")
        self.assertNotIn("主方向：", " ".join(eq1["queries_used"]["bocha"]))
        self.assertTrue(any("AI替代" in k for k in eq1["keywords"]))
        self.assertTrue(any("天花板" in k for k in eq1["keywords"]))
        w2_3 = b1["wave2_queries"]
        self.assertEqual(w2_3["stage"], 3)
        self.assertEqual(w2_3["schema_version"], "1.0")
        self.assertEqual([q["id"] for q in w2_3["queries"]], ["W2-1", "W2-2", "W2-3"])
        self.assertIn("source_distribution", b1["stats"])
        self.assertIn("max_items_cap", b1["stats"])
        for it in b1["items"]:
            self.assertEqual(set(it.keys()), {"id", "source", "title", "url", "snippet", "published_at"})

        # 2. stage1_text takes priority over topic
        st_prio, b_prio = self._post("/opc/api/evidence-pack", {
            "nickname": "钟蔚",
            "access_code": "test_camp_code_2026",
            "stage": 2,
            "stage1_text": "```yaml\nfrom_stage: 1\nbusiness_direction: \"跨境亚马逊视觉设计与详情页转化优化（独立站与A+页面视觉外包）\"\ntarget_audience: \"深圳亚马逊品牌出海卖家\"\ncore_offer: \"3800元A+页面视觉诊断重构\"\n```",
            "topic": "无关干扰词",
        })
        self.assertEqual(st_prio, 200)
        self.assertEqual(b_prio["extracted_query"]["archetype"], "ecommerce_creative")
        self.assertIn("A+", " ".join(b_prio["extracted_query"]["keywords"]))
        self.assertEqual(b_prio["wave2_queries"]["stage"], 2)
        self.assertEqual([q["id"] for q in b_prio["wave2_queries"]["queries"]], ["W2-1", "W2-2", "W2-3"])

        # 3. manual mode (keywords only) still produces valid wave2_queries and never errors or returns null
        for st_m in (1, 2, 3):
            st_res, b_m = self._post("/opc/api/evidence-pack", {
                "nickname": "钟蔚",
                "access_code": "test_camp_code_2026",
                "stage": st_m,
                "keywords": ["产后盆底肌康复"],
            })
            self.assertEqual(st_res, 200)
            self.assertEqual(b_m["extracted_query"]["source"], "manual")
            self.assertEqual(b_m["extracted_query"]["archetype"], "health_rehab_local")
            w2_m = b_m["wave2_queries"]
            self.assertIsInstance(w2_m, dict)
            self.assertEqual(w2_m["stage"], st_m)
            if st_m == 1:
                self.assertEqual(w2_m["queries"], [])
            else:
                self.assertEqual(len(w2_m["queries"]), 3)

        # 4. non-string topic rejected with 400 INVALID_PARAMS (charged=False)
        st_bad, b_bad = self._post("/opc/api/evidence-pack", {
            "nickname": "测试船员A",
            "access_code": "test_camp_code_2026",
            "stage": 1,
            "topic": ["bad"],
        })
        self.assertEqual(st_bad, 400)
        self.assertEqual(b_bad["error_code"], "INVALID_PARAMS")
        self.assertFalse(b_bad["quota"]["charged"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
