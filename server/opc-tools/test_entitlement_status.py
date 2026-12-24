import unittest

import db


class CertificateStatusAccessTests(unittest.TestCase):
    def test_only_known_approved_statuses_grant_access(self):
        for value in ("", "未交", "需补齐", "跳过", "optonGSaHE", "unknown"):
            with self.subTest(value=value):
                self.assertFalse(db.is_feishu_unlocked({"w02_status": value})[0])
        for value in ("达标(已发证)", "标杆(已发VIP券)", "已交工具1"):
            with self.subTest(value=value):
                self.assertTrue(db.is_feishu_unlocked({"w02_status": value})[0])

    def test_explicit_tool_unlock_remains_independent_of_certificate(self):
        self.assertTrue(db.is_feishu_unlocked({
            "w02_status": "未交",
            "feishu_unlock_raw": "已交工具1作业(解锁工具2+3)",
        })[0])


if __name__ == "__main__":
    unittest.main()
