#!/usr/bin/env python3
"""Unit & HTTP API tests for OPC Team Wall (/opc/api/team-wall/*)."""

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

THIS_DIR = Path(__file__).resolve().parent
if str(THIS_DIR) not in sys.path:
    sys.path.insert(0, str(THIS_DIR))

os.environ.setdefault("OPC_DATA_DIR", tempfile.mkdtemp(prefix="opc_tw_test_"))
os.environ["OPC_ACCESS_CODE"] = "test_passcode_999"
os.environ["OPC_SESSION_SECRET"] = "unit_test_secret_abc"
os.environ["OPC_SERVE_STATIC"] = "1"

import config  # noqa: E402
import db  # noqa: E402
import server  # noqa: E402
import team_wall  # noqa: E402


SAMPLE_RAW_MASTER = [
    {
        "record_id": "rec_pub_1",
        "fields": {
            "微信名（群昵称）": "鹏鹏",
            "是否纳入公开墙": "是",
            "方向状态": "已定方向",
            "面向客群": "ToC",
            "商业模式类型": "课程社群与知识产品",
            "目标": "成就影响",
            "预期下限": "1–2档(副业/个体)",
            "预期上限": "3–4档",
            "精确预期": "保1争4",
            "核心能力": "复杂问题拆解与落地推进",
            "第1关选定方向": "青少年PBL项目制实践课程",
            "方向确认时间": "2026-12-19 12:45",
            "个人背景与能提供": "",
            "目前卡点与想找队友": "",
            "W01 找方向": "达标(已发证)",
            "W02 做预判": "达标(已发证)",
            "W02-模块1-一句话": "模块1初版切口",
            "W02-模块2-一句话": "聚焦青少年PBL寒暑假营标准化放量，锁定家长口碑复购",
            # Sensitive / private fields that MUST NEVER leak:
            "手机号": "13800138000",
            "微信号": "wx_private_pengpeng",
            "W02-最新预判报告": {"text": "个人报告", "link": "https://qiaoboose.com/opc/r/secret_job_1"},
            "模块1私密原文": "私密家庭收入细节绝不能泄露",
            "实付费用底账": "2980元内部折扣",
            "内部助教跟进备注": "高潜学员内部备注",
        },
    },
    {
        "record_id": "rec_pub_2",
        "fields": {
            "微信名（群昵称）": "李翔",
            "是否纳入公开墙": "是",
            "方向状态": "已定方向",
            "面向客群": "ToB",
            "商业模式类型": "AI工具与工作流产品",
            "目标": "作品资产",
            "预期下限": "1–2档(副业/个体)",
            "预期上限": "3–4档",
            "精确预期": "保1争4",
            "核心能力": "线下成交与AI工作流可控交付",
            "第1关选定方向": "为非技术老板搭建AI工作流",
            "方向确认时间": "2026-12-19 16:15",
            "个人背景与能提供": "老背景",
            "目前卡点与想找队友": "老卡点",
            "W01 找方向": "标杆(已发VIP券)",
            "W02 做预判": "已交工具1",
            "私密红线": "绝对私密",
        },
    },
    {
        "record_id": "rec_private_excluded",
        "fields": {
            "微信名（群昵称）": "不公开船员",
            "是否纳入公开墙": "否",
            "方向状态": "已定方向",
            "面向客群": "ToB",
            "商业模式类型": "咨询诊断与定制服务",
            "目标": "务实创收",
            "预期下限": "3–4档(小成/工作室)",
            "预期上限": "5档+",
            "精确预期": "保3争5",
            "核心能力": "绝不该出现在公开墙",
            "第1关选定方向": "绝不该出现在公开墙",
            "方向确认时间": "2026-12-20 10:00",
        },
    },
    {
        "record_id": "rec_private_zhongwei",
        "fields": {
            "微信名（群昵称）": "钟蔚",
            "是否纳入公开墙": "否",
            "批次/身份": "实战型创客",
            "方向状态": "尚未定方向",
            "内部助教跟进备注": "绝不能透出的内部备注_钟蔚",
        },
    },
    {
        "record_id": "rec_test_placeholder",
        "fields": {
            "微信名（群昵称）": "测试账号1",
            "是否纳入公开墙": "否",
        },
    },
    {
        "record_id": "rec_empty_row",
        "fields": {
            "微信名（群昵称）": "",
            "是否纳入公开墙": "否",
        },
    },
]

SAMPLE_RAW_PROFILES = [
    {
        "record_id": "prof_old",
        "fields": {
            "微信群昵称": " 鹏鹏 ",
            "个人背景与能提供": "旧版背景",
            "目前卡点与想找队友": "旧版卡点",
            "补充时间": "2026-12-21 10:00:00",
        },
    },
    {
        "record_id": "prof_new",
        "fields": {
            "微信群昵称": "鹏鹏",
            "个人背景与能提供": "新版背景：10年项目设计经验",
            "目前卡点与想找队友": "新版卡点：想找获客搭子",
            "补充时间": "2026-12-22 09:30:00",
        },
    },
    {
        "record_id": "prof_partial",
        "fields": {
            "微信群昵称": "李翔",
            "个人背景与能提供": "新背景覆盖",
            "目前卡点与想找队友": "",  # empty should NOT wipe Base 1's existing value
            "补充时间": "2026-12-22 11:00:00",
        },
    },
]

SAMPLE_RAW_TEAMS = [
    {
        "record_id": "team_rec_1",
        "fields": {
            "队名": "AI落地互助队",
            "队长微信群昵称": "李翔",
            "面向客群": "ToB",
            "商业模式类型": "AI工具与工作流产品",
            "预期偏好": "1–2档(副业/个体)",
            "队伍目的": "死磕第2-3关市场预判与首单",
            "队伍机制": "每周日晚互评，正式作业回大群，官方不进小群托管",
            "招募船员偏好": "优先ToB/AI方向",
            "招募正文": "招募同频伙伴，队长仅做节奏提醒不代做。",
            "已确认成员昵称": "鹏鹏， 未知昵称X、李翔; 未知昵称Y\n鹏鹏",
            "招募状态": "招募中",
            "创建时间": "2026-12-22 10:00:00",
        },
    }
]


class TestTeamWallUnit(unittest.TestCase):
    def setUp(self):
        team_wall.invalidate_cache()

    def test_public_base2_coordinates_and_master_boundary(self):
        self.assertEqual(config.TEAM_WALL_MASTER_APP_TOKEN, "WX0dwJJSviUXwgksZO8caEK1ndb")
        self.assertEqual(config.TEAM_WALL_MASTER_TABLE_ID, "tblvPBcPTZXR0ulX")
        self.assertEqual(config.TEAM_WALL_PUBLIC_APP_TOKEN, "Eoylb2MEKadSkqseP81cHSXtnfd")
        self.assertEqual(config.TEAM_WALL_TEAMS_TABLE_ID, "tblJskzzgJNCxHuE")
        self.assertEqual(config.TEAM_WALL_PROFILES_TABLE_ID, "tbl0EZBMxLlqpnBm")
        self.assertEqual(
            config.TEAM_WALL_PUBLIC_BASE_URL,
            "https://scn56ft587i4.feishu.cn/wiki/Tc0bwOwpHisBuqkrA1scWXhrnWb",
        )
        # Verify Base 2 table schema field alignment (12 cols Table 1 + 4 cols Table 2)
        expected_t1_fields = {
            "队名", "队长微信群昵称", "面向客群", "商业模式类型", "预期偏好",
            "队伍目的", "队伍机制", "招募船员偏好", "招募正文", "已确认成员昵称",
            "招募状态", "创建时间",
        }
        actual_t1_fields = set(team_wall.LIMITS_TEAM.keys()) | {"面向客群", "商业模式类型", "预期偏好", "招募状态", "创建时间"}
        self.assertEqual(actual_t1_fields, expected_t1_fields)
        self.assertEqual(len(actual_t1_fields), 12)
        expected_t2_fields = {"微信群昵称", "个人背景与能提供", "目前卡点与想找队友", "补充时间"}
        actual_t2_fields = set(team_wall.LIMITS_PROFILE.keys()) | {"补充时间"}
        self.assertEqual(actual_t2_fields, expected_t2_fields)
        self.assertEqual(len(actual_t2_fields), 4)

    def test_whitelist_and_public_gate(self):
        crew = team_wall.sanitize_master_records(SAMPLE_RAW_MASTER)
        self.assertEqual(len(crew), 2)
        names = [c["微信名（群昵称）"] for c in crew]
        self.assertEqual(names, ["鹏鹏", "李翔"])
        self.assertEqual(len(team_wall.MASTER_PUBLIC_WHITELIST), 13)
        expected_keys = set(team_wall.CREW_PUBLIC_OUTPUT_KEYS)
        for rec in crew:
            self.assertEqual(set(rec.keys()), expected_keys)
        dumped = json.dumps(crew, ensure_ascii=False)
        self.assertNotIn("私密家庭收入", dumped)
        self.assertNotIn("2980元内部折扣", dumped)
        self.assertNotIn("不公开船员", dumped)
        self.assertNotIn("13800138000", dumped)
        self.assertNotIn("wx_private_pengpeng", dumped)
        self.assertNotIn("secret_job_1", dumped)

    def test_stages_cert_detection_skip_stage_and_no_fabrication(self):
        # Verify 6-stage extensible registry metadata
        meta = team_wall.get_public_stage_meta()
        self.assertEqual([m["stage"] for m in meta], [1, 2, 3, 4, 5, 6])
        self.assertEqual([m["badge"] for m in meta], ["寻向者", "洞察者", "探需者", "造物者", "掌舵者", "通关王"])
        self.assertEqual([m["enabled"] for m in meta], [True, True, False, False, False, False])
        self.assertNotIn("status_fields", json.dumps(meta, ensure_ascii=False))

        # Verify certification parser positive & negative cases
        for pos in ("达标(已发证)", "标杆(已发VIP券)", "已发证", "已通关"):
            self.assertTrue(team_wall.is_stage_certified(pos), f"Expected certified for {pos}")
        for neg in ("", "未交", "需补齐", "已交工具1", "待发证", "待审核", "未达标", "未通关"):
            self.assertFalse(team_wall.is_stage_certified(neg), f"Expected NOT certified for {neg}")

        # Verify multi-module priority + dual certified + skip-stage backfill + empty summary (no fabrication)
        raw_cases = [
            SAMPLE_RAW_MASTER[0],  # 鹏鹏: W01+W02 certified, M2 overrides M1
            SAMPLE_RAW_MASTER[1],  # 李翔: W01 VIP certified, W02 已交工具1 (not certified)
            {
                "record_id": "rec_skip_xiaozhi",
                "fields": {
                    "微信名（群昵称）": "小志",
                    "是否纳入公开墙": "是",
                    "方向状态": "尚未定方向",
                    "面向客群": "",
                    "商业模式类型": "",
                    "目标": "成就影响",
                    "预期下限": "1–2档(副业/个体)",
                    "预期上限": "3–4档",
                    "精确预期": "保2争3",
                    "核心能力": "",
                    "第1关选定方向": "",
                    "方向确认时间": "",
                    "W01 找方向": "",
                    "W02 做预判": "达标(已发证)",
                    "W02-模块1-一句话": "",
                    "手机号": "13999999999",
                },
            },
            {
                "record_id": "rec_in_progress",
                "fields": {
                    "微信名（群昵称）": "推进中同学",
                    "是否纳入公开墙": "是",
                    "方向状态": "尚未定方向",
                    "W01 找方向": "未交",
                    "W02 做预判": "",
                },
            },
        ]
        crew = team_wall.sanitize_master_records(raw_cases)
        by_name = {c["微信名（群昵称）"]: c for c in crew}

        # 鹏鹏: dual certified, highest=2, M2 summary prioritized over M1
        p = by_name["鹏鹏"]
        self.assertTrue(p["w01_certified"])
        self.assertTrue(p["w02_certified"])
        self.assertEqual(p["highest_certified_stage"], 2)
        self.assertEqual(p["w02_summary"], "聚焦青少年PBL寒暑假营标准化放量，锁定家长口碑复购")
        self.assertEqual(len(p["stages"]), 2)
        self.assertEqual(p["stages"][0]["badge"], "寻向者")
        self.assertTrue(p["stages"][0]["certified"])
        self.assertEqual(p["stages"][1]["badge"], "洞察者")
        self.assertTrue(p["stages"][1]["certified"])
        self.assertEqual(p["stages"][1]["summary"], p["w02_summary"])

        # 李翔: W01 certified only, W02 not certified
        lx = by_name["李翔"]
        self.assertTrue(lx["w01_certified"])
        self.assertFalse(lx["w02_certified"])
        self.assertEqual(lx["highest_certified_stage"], 1)
        self.assertEqual(lx["w02_status"], "已交工具1")
        self.assertEqual(lx["w02_summary"], "")

        # 小志 (skip-stage/backfill): W02 certified, NEVER "尚未定方向", NEVER fabricate w02_summary
        xz = by_name["小志"]
        self.assertFalse(xz["w01_certified"])
        self.assertTrue(xz["w02_certified"])
        self.assertEqual(xz["highest_certified_stage"], 2)
        self.assertEqual(xz["方向状态"], "已定方向")
        self.assertEqual(xz["w02_summary"], "")
        self.assertEqual(xz["stages"][1]["summary"], "")
        self.assertNotIn("13999999999", json.dumps(xz, ensure_ascii=False))

        # 推进中同学: uncertified stays 尚未定方向
        ip = by_name["推进中同学"]
        self.assertEqual(ip["highest_certified_stage"], 0)
        self.assertEqual(ip["方向状态"], "尚未定方向")

    def test_profile_latest_merge(self):
        crew = team_wall.sanitize_master_records(SAMPLE_RAW_MASTER)
        latest = team_wall.extract_latest_profiles(SAMPLE_RAW_PROFILES)
        merged = team_wall.merge_profiles_into_crew(crew, latest)
        by_name = {c["微信名（群昵称）"]: c for c in merged}
        self.assertEqual(by_name["鹏鹏"]["个人背景与能提供"], "新版背景：10年项目设计经验")
        self.assertEqual(by_name["鹏鹏"]["目前卡点与想找队友"], "新版卡点：想找获客搭子")
        self.assertTrue(by_name["鹏鹏"]["w02_certified"])
        self.assertEqual(by_name["鹏鹏"]["highest_certified_stage"], 2)
        # Partial non-empty override keeps existing non-empty value for empty field
        self.assertEqual(by_name["李翔"]["个人背景与能提供"], "新背景覆盖")
        self.assertEqual(by_name["李翔"]["目前卡点与想找队友"], "老卡点")
        for rec in merged:
            self.assertEqual(set(rec.keys()), set(team_wall.CREW_PUBLIC_OUTPUT_KEYS))

    def test_team_member_splitting_autolink_and_fallback(self):
        crew = team_wall.sanitize_master_records(SAMPLE_RAW_MASTER)
        teams = team_wall.enrich_teams(SAMPLE_RAW_TEAMS, crew)
        self.assertEqual(len(teams), 1)
        t = teams[0]
        # Captain 李翔 + 鹏鹏 + 未知昵称X + 未知昵称Y (deduped 李翔 & 鹏鹏)
        self.assertEqual([m["name"] for m in t["members"]], ["李翔", "鹏鹏", "未知昵称X", "未知昵称Y"])
        self.assertEqual([m["role"] for m in t["members"]], ["队长", "队员", "队员", "队员"])
        self.assertEqual(t["member_count"], 4)
        self.assertEqual(t["招募状态"], "招募中")
        self.assertNotIn("目标人数", t)
        self.assertNotIn("target_size", t)
        self.assertNotIn("missing_count", t)
        self.assertTrue(t["members"][0]["matched"])
        self.assertEqual(t["members"][0]["面向客群"], "ToB")
        self.assertTrue(t["members"][1]["matched"])
        self.assertEqual(t["members"][1]["商业模式类型"], "课程社群与知识产品")
        # Unmatched graceful fallback
        self.assertFalse(t["members"][2]["matched"])
        self.assertEqual(t["members"][2]["核心能力"], "")
        self.assertFalse(t["members"][3]["matched"])

    def test_no_target_size_compat_and_min_member_count(self):
        self.assertFalse(hasattr(team_wall, "VALID_TARGET_SIZES"))
        crew = team_wall.sanitize_master_records(SAMPLE_RAW_MASTER)
        raw_cases = [
            # Case 1: Feishu table already dropped 目标人数 column, only captain
            {
                "record_id": "team_no_col",
                "fields": {
                    "队名": "无上限单人发起队",
                    "队长微信群昵称": "鹏鹏",
                    "面向客群": "ToC",
                    "商业模式类型": "课程社群与知识产品",
                    "预期偏好": "不限",
                    "队伍目的": "一起推进第2关验证",
                    "队伍机制": "每周互评，正式作业回大群",
                    "招募船员偏好": "同频伙伴",
                    "招募正文": "欢迎申请，队长不代做。",
                    "已确认成员昵称": "",
                    "招募状态": "招募中",
                    "创建时间": "2026-12-22 12:00:00",
                },
            },
            # Case 2: Legacy Feishu row still carries 目标人数 column -> ignored cleanly
            {
                "record_id": "team_legacy_col",
                "fields": {
                    "队名": "存量兼容队",
                    "队长微信群昵称": "李翔",
                    "面向客群": "ToB",
                    "商业模式类型": "AI工具与工作流产品",
                    "预期偏好": "不限",
                    "目标人数": "5",
                    "队伍目的": "一起推进第2关验证",
                    "队伍机制": "每周互评，正式作业回大群",
                    "招募船员偏好": "同频伙伴",
                    "招募正文": "欢迎申请，队长不代做。",
                    "已确认成员昵称": "鹏鹏",
                    "招募状态": "已满员",
                    "创建时间": "2026-12-22 11:00:00",
                },
            },
            # Case 3: Team name present but empty captain -> member_count floors at 1
            {
                "record_id": "team_min_floor",
                "fields": {
                    "队名": "保底计数队",
                    "队长微信群昵称": "",
                    "已确认成员昵称": "",
                    "招募状态": "招募中",
                    "创建时间": "2026-12-22 09:00:00",
                },
            },
        ]
        teams = team_wall.enrich_teams(raw_cases, crew)
        by_id = {t["record_id"]: t for t in teams}
        self.assertEqual(by_id["team_no_col"]["member_count"], 1)
        self.assertEqual(by_id["team_no_col"]["招募状态"], "招募中")
        self.assertEqual(by_id["team_legacy_col"]["member_count"], 2)
        self.assertEqual(by_id["team_legacy_col"]["招募状态"], "已满员")
        self.assertEqual(by_id["team_min_floor"]["member_count"], 1)
        for t in teams:
            self.assertNotIn("目标人数", t)
            self.assertNotIn("target_size", t)
            self.assertNotIn("missing_count", t)

    def test_validation_and_forbidden_words(self):
        # Legitimate disclaimers must PASS without 目标人数
        ok_body = {
            "队名": "合规实操队",
            "队长微信群昵称": "鹏鹏",
            "面向客群": "ToC",
            "商业模式类型": "课程社群与知识产品",
            "预期偏好": "1-2档(副业/个体)",  # ASCII hyphen normalized to en-dash
            "队伍目的": "冲刺第2关预判与首单验证",
            "队伍机制": "每周互评，正式作业回大群，官方不进小群托管",
            "招募船员偏好": "同频实干伙伴",
            "招募正文": "队长仅做节奏提醒，不代做不兜底，欢迎私聊。",
        }
        fields = team_wall.validate_team_input(ok_body)
        self.assertEqual(fields["预期偏好"], "1–2档(副业/个体)")
        self.assertNotIn("目标人数", fields)
        self.assertEqual(fields["招募状态"], "招募中")

        # Legacy client passing 目标人数 (even arbitrary value) is silently ignored and omitted from Feishu payload
        legacy_body = dict(ok_body, 目标人数="99")
        legacy_fields = team_wall.validate_team_input(legacy_body)
        self.assertNotIn("目标人数", legacy_fields)

        # Forbidden term must FAIL
        bad_body = dict(ok_body, 招募正文="加入我们付费进群，保底变现稳赚不赔")
        with self.assertRaises(team_wall.TeamWallValidationError):
            team_wall.validate_team_input(bad_body)

        bad_ctx = dict(ok_body, 队伍机制="承诺官方托管带队，助教进小群代做作业")
        with self.assertRaises(team_wall.TeamWallValidationError):
            team_wall.validate_team_input(bad_ctx)

        # Length cap must FAIL
        too_long = dict(ok_body, 招募正文="字" * 141)
        with self.assertRaises(team_wall.TeamWallValidationError):
            team_wall.validate_team_input(too_long)

        # Profile empty both fields must FAIL
        with self.assertRaises(team_wall.TeamWallValidationError):
            team_wall.validate_profile_input({"微信群昵称": "鹏鹏", "个人背景与能提供": "", "目前卡点与想找队友": ""})

    def test_captain_candidates_privacy_and_official_host(self):
        crew = team_wall.sanitize_master_records(SAMPLE_RAW_MASTER)
        cands = team_wall.extract_captain_candidates(
            SAMPLE_RAW_MASTER,
            crew,
            extra_roster_names=["鹏鹏", "额外花名册成员", "test2", "乔不不斯"],
        )
        # First candidate MUST be official host
        self.assertEqual(cands[0]["name"], team_wall.OFFICIAL_HOST_CANONICAL)
        self.assertTrue(cands[0]["is_official_host"])
        self.assertEqual(cands[0]["official_badge"], "案主领队")
        self.assertIn("钟蔚", cands[0]["search_aliases"])
        self.assertIn("乔不不斯", cands[0]["search_aliases"])

        cand_names = [c["name"] for c in cands]
        # Public wall + non-public active + extra roster included; test & blank excluded; deduped
        self.assertIn("鹏鹏", cand_names)
        self.assertIn("李翔", cand_names)
        self.assertIn("不公开船员", cand_names)
        self.assertIn("钟蔚", cand_names)
        self.assertIn("额外花名册成员", cand_names)
        self.assertNotIn("测试账号1", cand_names)
        self.assertNotIn("test2", cand_names)
        self.assertNotIn("", cand_names)
        self.assertEqual(len(cand_names), len(set(n.lower() for n in cand_names)))

        by_name = {c["name"]: c for c in cands}
        self.assertTrue(by_name["鹏鹏"]["in_public_wall"])
        self.assertFalse(by_name["不公开船员"]["in_public_wall"])
        self.assertFalse(by_name["钟蔚"]["in_public_wall"])
        # Zero private fields leaked into candidate entries
        dumped = json.dumps(cands, ensure_ascii=False)
        self.assertNotIn("绝不该出现在公开墙", dumped)
        self.assertNotIn("绝不能透出的内部备注", dumped)
        self.assertNotIn("实战型创客", dumped)
        self.assertNotIn("保3争5", dumped)

    def test_official_host_aliases_and_optional_business_model(self):
        for alias in (
            "乔不不斯（案主）",
            "乔不不斯(案主)",
            "乔不不斯",
            "案主·乔不不斯",
            "案主乔不不斯",
            "钟蔚（案主·乔不不斯）",
            "钟蔚（案主）",
        ):
            self.assertTrue(team_wall.is_official_host_nickname(alias), f"Expected official host: {alias}")
        for non_host in ("鹏鹏", "李翔", "钟蔚", "自由手输队长"):
            self.assertFalse(team_wall.is_official_host_nickname(non_host), f"Unexpected official host: {non_host}")

        base_body = {
            "队名": "案主专题共创队",
            "队长微信群昵称": "乔不不斯（案主）",
            "面向客群": "ToB",
            "预期偏好": "不限",
            "队伍目的": "一起跑通高价值验证闭环",
            "队伍机制": "每周互评，正式作业回大群交",
            "招募船员偏好": "愿意高频实干的伙伴",
            "招募正文": "专题共创小队，节奏推进不代做。",
        }
        # Omitted 商业模式类型 -> passes and OMITS key from Feishu payload
        fields_omitted = team_wall.validate_team_input(base_body)
        self.assertNotIn("商业模式类型", fields_omitted)
        self.assertEqual(fields_omitted["队长微信群昵称"], "乔不不斯（案主）")

        # Empty string 商业模式类型 -> passes and OMITS key from Feishu payload
        fields_empty = team_wall.validate_team_input(dict(base_body, 商业模式类型="  "))
        self.assertNotIn("商业模式类型", fields_empty)

        # Invalid non-empty 商业模式类型 -> rejected with TeamWallValidationError
        with self.assertRaises(team_wall.TeamWallValidationError):
            team_wall.validate_team_input(dict(base_body, 商业模式类型="不存在的商业模式"))

        # Enrich official host team record with missing 商业模式类型
        crew = team_wall.sanitize_master_records(SAMPLE_RAW_MASTER)
        rec = {
            "record_id": "rec_host_1",
            "fields": dict(fields_omitted, 已确认成员昵称="鹏鹏"),
        }
        enriched = team_wall.enrich_teams([rec], crew)
        self.assertEqual(len(enriched), 1)
        t = enriched[0]
        self.assertTrue(t["is_official_host"])
        self.assertEqual(t["official_badge"], "案主领队")
        self.assertTrue(bool(t["official_summary"]))
        self.assertEqual(t["商业模式类型"], "")
        self.assertTrue(t["members"][0]["is_official_host"])
        self.assertTrue(t["members"][0]["matched"])
        self.assertEqual(t["members"][0]["official_badge"], "案主领队")
        self.assertFalse(t["members"][1]["is_official_host"])
        self.assertTrue(t["members"][1]["matched"])


class TestTeamWallHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.OpcToolsHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        team_wall.invalidate_cache()
        self.written_teams = []
        self.written_profiles = []

    def _req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        raw = None
        if body is not None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        resp_body = resp.read().decode("utf-8", errors="replace")
        resp_headers = dict(resp.getheaders())
        conn.close()
        return resp.status, resp_headers, resp_body

    def _fake_feishu_req(self, path, method="GET", body=None, token="", timeout=18):
        if method == "GET":
            if config.TEAM_WALL_MASTER_TABLE_ID in path:
                return {"code": 0, "data": {"items": SAMPLE_RAW_MASTER, "has_more": False}}
            if config.TEAM_WALL_TEAMS_TABLE_ID in path:
                return {"code": 0, "data": {"items": SAMPLE_RAW_TEAMS + self.written_teams, "has_more": False}}
            if config.TEAM_WALL_PROFILES_TABLE_ID in path:
                return {"code": 0, "data": {"items": SAMPLE_RAW_PROFILES + self.written_profiles, "has_more": False}}
        if method == "POST":
            # Guard: NEVER allow any write to Base 1
            self.assertNotIn(config.TEAM_WALL_MASTER_APP_TOKEN, path)
            self.assertNotIn(config.TEAM_WALL_MASTER_TABLE_ID, path)
            rec = {"record_id": f"rec_new_{len(self.written_teams) + len(self.written_profiles) + 1}", "fields": body["fields"]}
            if config.TEAM_WALL_TEAMS_TABLE_ID in path:
                self.written_teams.append(rec)
            elif config.TEAM_WALL_PROFILES_TABLE_ID in path:
                self.written_profiles.append(rec)
            return {"code": 0, "data": {"record": rec}}
        raise AssertionError(f"Unexpected Feishu call: {method} {path}")

    def test_direct_access_without_passcode_and_crud_flow(self):
        # 1. Compatibility endpoints /auth and /logout always return 200 {ok: true, authenticated: true} + X-Robots-Tag
        for ep in ("/opc/api/team-wall/auth", "/opc-api/team-wall/auth", "/opc/api/team-wall/logout", "/opc-api/team-wall/logout"):
            st, hdrs, raw = self._req("POST", ep, body={})
            self.assertEqual(st, 200, f"Expected 200 on {ep}, got {st} {raw}")
            self.assertEqual(hdrs.get("X-Robots-Tag") or hdrs.get("x-robots-tag"), "noindex, nofollow")
            payload = json.loads(raw)
            self.assertEqual(payload, {"ok": True, "authenticated": True})

        with mock.patch("feishu_client.get_tenant_token", return_value="fake_tok"), \
             mock.patch("feishu_client._feishu_req", side_effect=self._fake_feishu_req):
            # 2. Direct GET /data without any passcode or Cookie -> 200 with strict 13-field whitelist & 0 master token leak
            for ep in ("/opc/api/team-wall/data", "/opc-api/team-wall/data?refresh=1"):
                st, hdrs, raw = self._req("GET", ep)
                self.assertEqual(st, 200, f"Expected 200 without auth on {ep}, got {st} {raw}")
                self.assertEqual(hdrs.get("X-Robots-Tag") or hdrs.get("x-robots-tag"), "noindex, nofollow")
                self.assertNotIn("WX0dwJJSviUXwgksZO8caEK1ndb", raw)
                self.assertNotIn("私密家庭收入", raw)
                self.assertNotIn("2980元内部折扣", raw)
                self.assertNotIn("绝不该出现在公开墙", raw)
                self.assertNotIn("13800138000", raw)
                self.assertNotIn("wx_private_pengpeng", raw)
                self.assertNotIn("secret_job_1", raw)
                data = json.loads(raw)
                self.assertTrue(data["ok"])
                self.assertEqual(len(data["crew"]), 2)
                self.assertEqual(len(data["stage_meta"]), 6)
                self.assertFalse(data["cached"])
                self.assertEqual(data["feishu_team_base_url"], config.TEAM_WALL_PUBLIC_BASE_URL)
                self.assertEqual(
                    data["feishu_team_base_url"],
                    "https://scn56ft587i4.feishu.cn/wiki/Tc0bwOwpHisBuqkrA1scWXhrnWb",
                )
                for c in data["crew"]:
                    self.assertEqual(set(c.keys()), set(team_wall.CREW_PUBLIC_OUTPUT_KEYS))
                self.assertEqual(len(data["teams"]), 1)
                self.assertEqual(data["teams"][0]["member_count"], 4)
                self.assertEqual(data["teams"][0]["招募状态"], "招募中")
                self.assertNotIn("目标人数", data["teams"][0])
                self.assertNotIn("target_size", data["teams"][0])
                self.assertNotIn("missing_count", data["teams"][0])

            # Second call hits cache (still without auth)
            st2, _, raw2 = self._req("GET", "/opc/api/team-wall/data")
            self.assertEqual(st2, 200)
            self.assertTrue(json.loads(raw2)["cached"])

            # ?refresh=1 bypasses cache
            st3, _, raw3 = self._req("GET", "/opc/api/team-wall/data?refresh=1")
            self.assertEqual(st3, 200)
            self.assertFalse(json.loads(raw3)["cached"])

            # 3. Direct POST /teams without passcode/Cookie writes to Base 2 Table 1, invalidates cache, returns enriched team
            st4, hdrs4, raw4 = self._req(
                "POST",
                "/opc/api/team-wall/teams",
                body={
                    "队名": "新建测试队",
                    "队长微信群昵称": "鹏鹏",
                    "面向客群": "ToC",
                    "商业模式类型": "课程社群与知识产品",
                    "预期偏好": "1–2档(副业/个体)",
                    "队伍目的": "一起跑通第2关市场预判",
                    "队伍机制": "每周互评1次，作业回大群交",
                    "招募船员偏好": "ToC方向优先",
                    "招募正文": "欢迎同频伙伴加入，队长不代做。",
                    "已确认成员昵称": "未上墙新伙伴",
                },
            )
            self.assertEqual(st4, 200)
            self.assertEqual(hdrs4.get("X-Robots-Tag") or hdrs4.get("x-robots-tag"), "noindex, nofollow")
            res4 = json.loads(raw4)
            self.assertTrue(res4["ok"])
            self.assertEqual(res4["team"]["队名"], "新建测试队")
            self.assertEqual(res4["team"]["member_count"], 2)
            self.assertEqual(res4["team"]["招募状态"], "招募中")
            self.assertNotIn("目标人数", res4["team"])
            self.assertNotIn("target_size", res4["team"])
            self.assertNotIn("missing_count", res4["team"])
            self.assertNotIn("目标人数", self.written_teams[-1]["fields"])
            self.assertEqual(len(res4["team"]["members"]), 2)
            self.assertTrue(res4["team"]["members"][0]["matched"])
            self.assertFalse(res4["team"]["members"][1]["matched"])

            # Legacy client passing 目标人数 still succeeds without auth and omits 目标人数 from Feishu write
            st4b, _, raw4b = self._req(
                "POST",
                "/opc/api/team-wall/teams",
                body={
                    "队名": "旧客户端兼容队",
                    "队长微信群昵称": "李翔",
                    "面向客群": "ToB",
                    "商业模式类型": "AI工具与工作流产品",
                    "预期偏好": "不限",
                    "目标人数": "5",
                    "队伍目的": "验证旧客户端字段兼容",
                    "队伍机制": "每周互评，正式作业回大群",
                    "招募船员偏好": "同频伙伴",
                    "招募正文": "欢迎加入，队长不代做。",
                },
            )
            self.assertEqual(st4b, 200)
            res4b = json.loads(raw4b)
            self.assertTrue(res4b["ok"])
            self.assertEqual(res4b["team"]["member_count"], 1)
            self.assertNotIn("目标人数", res4b["team"])
            self.assertNotIn("目标人数", self.written_teams[-1]["fields"])

            # 4. Direct POST /profile without passcode/Cookie writes to Base 2 Table 2, invalidates cache, merges into crew
            st5, hdrs5, raw5 = self._req(
                "POST",
                "/opc/api/team-wall/profile",
                body={
                    "微信群昵称": "鹏鹏",
                    "个人背景与能提供": "最新实测背景",
                    "目前卡点与想找队友": "最新实测卡点",
                },
            )
            self.assertEqual(st5, 200)
            self.assertEqual(hdrs5.get("X-Robots-Tag") or hdrs5.get("x-robots-tag"), "noindex, nofollow")
            res5 = json.loads(raw5)
            self.assertTrue(res5["ok"])
            self.assertTrue(res5["matched_in_wall"])
            self.assertEqual(res5["crew_record"]["个人背景与能提供"], "最新实测背景")

    def test_candidates_official_host_free_input_and_optional_model_http(self):
        with mock.patch("feishu_client.get_tenant_token", return_value="fake_tok"), \
             mock.patch("feishu_client._feishu_req", side_effect=self._fake_feishu_req):
            # 1. GET /data exposes full captain_candidates & roster_names with 0 private field leakage (no auth needed)
            st, _, raw = self._req("GET", "/opc/api/team-wall/data?refresh=1")
            self.assertEqual(st, 200)
            self.assertNotIn("绝不该出现在公开墙", raw)
            self.assertNotIn("绝不能透出的内部备注", raw)
            self.assertNotIn("WX0dwJJSviUXwgksZO8caEK1ndb", raw)
            data = json.loads(raw)
            # Public crew wall strictly remains 2 public members x 13 fields
            self.assertEqual(len(data["crew"]), 2)
            self.assertEqual([c["微信名（群昵称）"] for c in data["crew"]], ["鹏鹏", "李翔"])
            # Full candidates include official host first + 2 public + 2 non-public active = 5
            cands = data["captain_candidates"]
            self.assertEqual(cands[0]["name"], "乔不不斯（案主）")
            self.assertTrue(cands[0]["is_official_host"])
            self.assertEqual(cands[0]["official_badge"], "案主领队")
            self.assertIn("钟蔚", cands[0]["search_aliases"])
            roster_names = data["roster_names"]
            self.assertEqual(roster_names[0], "乔不不斯（案主）")
            self.assertIn("钟蔚", roster_names)
            self.assertIn("不公开船员", roster_names)
            self.assertNotIn("测试账号1", roster_names)

            # 2. Official host + empty 商业模式类型 succeeds without auth & omits 商业模式类型 from Feishu write
            st_h, _, raw_h = self._req(
                "POST",
                "/opc/api/team-wall/teams",
                body={
                    "队名": "案主领航共创队",
                    "队长微信群昵称": "乔不不斯（案主）",
                    "面向客群": "ToB",
                    "商业模式类型": "",
                    "预期偏好": "不限",
                    "队伍目的": "专题共创实战验证",
                    "队伍机制": "每周互评1次，正式作业回大群交",
                    "招募船员偏好": "实干同频船员",
                    "招募正文": "欢迎同频伙伴报名，节奏互助不代做。",
                },
            )
            self.assertEqual(st_h, 200)
            res_h = json.loads(raw_h)
            self.assertTrue(res_h["ok"])
            self.assertTrue(res_h["team"]["is_official_host"])
            self.assertEqual(res_h["team"]["official_badge"], "案主领队")
            self.assertEqual(res_h["team"]["商业模式类型"], "")
            self.assertTrue(res_h["team"]["members"][0]["is_official_host"])
            self.assertTrue(res_h["team"]["members"][0]["matched"])
            # Verify Feishu payload omitted 商业模式类型
            self.assertNotIn("商业模式类型", self.written_teams[-1]["fields"])

            # Verify GET /data?refresh=1 returns the official host team with empty 商业模式类型
            st_g, _, raw_g = self._req("GET", "/opc/api/team-wall/data?refresh=1")
            self.assertEqual(st_g, 200)
            teams_g = json.loads(raw_g)["teams"]
            host_team = [t for t in teams_g if t["队名"] == "案主领航共创队"][0]
            self.assertTrue(host_team["is_official_host"])
            self.assertEqual(host_team["official_badge"], "案主领队")
            self.assertEqual(host_team["商业模式类型"], "")

            # 3. Free-typed captain nickname NOT in candidate list succeeds without auth
            st_f, _, raw_f = self._req(
                "POST",
                "/opc/api/team-wall/teams",
                body={
                    "队名": "自由昵称实操队",
                    "队长微信群昵称": "自由手输群昵称99",
                    "面向客群": "ToC",
                    "预期偏好": "1–2档(副业/个体)",
                    "队伍目的": "冲刺第2关与首单",
                    "队伍机制": "每周互评，正式作业回大群交",
                    "招募船员偏好": "同频伙伴",
                    "招募正文": "欢迎加入，队长仅做节奏提醒不代做。",
                },
            )
            self.assertEqual(st_f, 200)
            res_f = json.loads(raw_f)
            self.assertTrue(res_f["ok"])
            self.assertEqual(res_f["team"]["队长微信群昵称"], "自由手输群昵称99")
            self.assertFalse(res_f["team"]["is_official_host"])
            self.assertEqual(res_f["team"]["商业模式类型"], "")
            self.assertNotIn("商业模式类型", self.written_teams[-1]["fields"])

            # 4. Invalid non-empty 商业模式类型 -> 400 and does NOT write to Feishu
            before_cnt = len(self.written_teams)
            st_bad, _, raw_bad = self._req(
                "POST",
                "/opc/api/team-wall/teams",
                body={
                    "队名": "非法模式拦截队",
                    "队长微信群昵称": "鹏鹏",
                    "面向客群": "ToC",
                    "商业模式类型": "随便乱填的模式",
                    "预期偏好": "不限",
                    "队伍目的": "验证非法枚举拦截",
                    "队伍机制": "每周互评，正式作业回大群交",
                    "招募船员偏好": "同频伙伴",
                    "招募正文": "欢迎加入，队长不代做。",
                },
            )
            self.assertEqual(st_bad, 400)
            self.assertEqual(json.loads(raw_bad)["error_code"], "VALIDATION_ERROR")
            self.assertEqual(len(self.written_teams), before_cnt)

    def test_validation_guards_and_other_routes_auth_unchanged(self):
        # 1. Forbidden words & validation limits are strictly enforced on POST /teams and POST /profile
        before_teams = len(self.written_teams)
        st_fw, hdrs_fw, raw_fw = self._req(
            "POST",
            "/opc/api/team-wall/teams",
            body={
                "队名": "违规测试队",
                "队长微信群昵称": "鹏鹏",
                "面向客群": "ToC",
                "预期偏好": "不限",
                "队伍目的": "测试拦截",
                "队伍机制": "每周互评",
                "招募船员偏好": "同频伙伴",
                "招募正文": "付费进群，保底变现稳赚不赔",
            },
        )
        self.assertEqual(st_fw, 400)
        self.assertEqual(hdrs_fw.get("X-Robots-Tag") or hdrs_fw.get("x-robots-tag"), "noindex, nofollow")
        self.assertEqual(json.loads(raw_fw)["error_code"], "VALIDATION_ERROR")
        self.assertEqual(len(self.written_teams), before_teams)

        before_profiles = len(self.written_profiles)
        st_pf, hdrs_pf, raw_pf = self._req(
            "POST",
            "/opc/api/team-wall/profile",
            body={
                "微信群昵称": "鹏鹏",
                "个人背景与能提供": "提供官方托管代做服务",
                "目前卡点与想找队友": "",
            },
        )
        self.assertEqual(st_pf, 400)
        self.assertEqual(hdrs_pf.get("X-Robots-Tag") or hdrs_pf.get("x-robots-tag"), "noindex, nofollow")
        self.assertEqual(json.loads(raw_pf)["error_code"], "VALIDATION_ERROR")
        self.assertEqual(len(self.written_profiles), before_profiles)

        # 2. Other protected routes (/opc/api/evidence-pack and /opc-api/auth/login) MUST retain strict passcode check
        st_ev, _, raw_ev = self._req(
            "POST",
            "/opc/api/evidence-pack",
            body={"stage": 1, "nickname": "鹏鹏", "access_code": "wrong_code", "keywords": ["AI"]},
        )
        self.assertEqual(st_ev, 401)
        ev_data = json.loads(raw_ev)
        self.assertEqual(ev_data["error_code"], "INVALID_AUTH")
        self.assertFalse(ev_data["quota"]["charged"])

        st_login, _, _ = self._req(
            "POST",
            "/opc-api/auth/login",
            body={"mode": "student", "nickname": "鹏鹏", "access_code": "wrong_code"},
        )
        self.assertEqual(st_login, 403)


if __name__ == "__main__":
    unittest.main()
