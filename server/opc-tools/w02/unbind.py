#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""服务端绑定管理 CLI：查看 / 解除 / 改绑 / 发放一次性绑定码。

线上用法（阿里云 ECS）：
  python3 /opt/qiaoboose-opc-tools/w02/unbind.py list
  python3 /opt/qiaoboose-opc-tools/w02/unbind.py <昵称>
  python3 /opt/qiaoboose-opc-tools/w02/unbind.py <device_id或openid>
  python3 /opt/qiaoboose-opc-tools/w02/unbind.py <昵称或device_id> --to <新昵称>
  python3 /opt/qiaoboose-opc-tools/w02/unbind.py issue-code <昵称>
  python3 /opt/qiaoboose-opc-tools/w02/unbind.py list-codes
"""

import os
import sys
from pathlib import Path

_OPC_TOOLS_DIR = str(Path(__file__).resolve().parents[1])
if _OPC_TOOLS_DIR not in sys.path:
    sys.path.insert(0, _OPC_TOOLS_DIR)


def _load_prod_env_if_present() -> None:
    env_path = Path("/etc/qiaoboose-opc-tools.env")
    if not env_path.is_file():
        return
    try:
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v
    except Exception:
        pass


_load_prod_env_if_present()

from w02 import auth, service  # noqa: E402


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    cmd = args[0]
    if cmd == "list":
        items = auth.list_bindings()
        if not items:
            print("当前无任何绑定记录。（文件：%s）" % auth.get_bindings_path())
            return 0
        for x in items:
            print(
                "%s | %s | %s | %s"
                % (x.get("bound_at"), x.get("name"), x.get("record_id"), x.get("openid"))
            )
        return 0

    if cmd == "list-codes":
        codes = auth.list_codes()
        if not codes:
            print("当前无未使用的绑定码。")
            return 0
        for code, info in codes.items():
            print(
                "%s | %s | %s | %s"
                % (code, info.get("name"), info.get("record_id"), info.get("created_at"))
            )
        return 0

    if cmd == "issue-code":
        if len(args) < 2:
            print("错误：issue-code 后需要跟飞书名单中的昵称")
            return 2
        target_name = args[1].strip()
        try:
            c = service.get_client()
            rec = service.find_record(c, target_name)
            if not rec:
                print("错误：飞书名单中找不到「%s」" % target_name)
                return 1
            code = auth.issue_code(str(rec.get("record_id")), target_name)
            print("一次性绑定码：%s（对应 %s，仅可用一次）" % (code, target_name))
            return 0
        except Exception as e:
            print("生成绑定码失败：%s: %s" % (type(e).__name__, e))
            return 1

    key = cmd
    to = None
    if "--to" in args:
        i = args.index("--to")
        if i + 1 >= len(args):
            print("错误：--to 后需要跟目标昵称")
            return 2
        to = args[i + 1].strip()

    entry = auth.unbind(key)
    if not entry:
        print("未找到绑定：%s" % key)
        return 1
    print("已解除绑定：%s (%s)" % (entry["name"], entry["openid"]))
    remain = auth.devices_of(entry.get("record_id"))
    if remain:
        print("该船员仍有 %d 台设备绑定；如需全部解除请用昵称执行解绑。" % len(remain))

    if to:
        try:
            c = service.get_client()
            rec = service.find_record(c, to)
            if not rec:
                print("错误：飞书名单中找不到「%s」，绑定已解除但未改绑" % to)
                return 1
            ok, new_entry, msg = auth.bind(entry["openid"], str(rec.get("record_id")), to)
            if not ok or not new_entry:
                print("改绑失败：%s（原绑定已解除）" % msg)
                return 1
            print("已改绑到：%s (%s)" % (new_entry["name"], new_entry["record_id"]))
        except Exception as e:
            print("改绑时出错：%s: %s（原绑定已解除）" % (type(e).__name__, e))
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
