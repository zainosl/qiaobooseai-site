#!/usr/bin/env python3
"""Live balance & quota queries for upstream APIs (TikHub, BochaAI, Tavily, and LLM budget tracker)."""
import concurrent.futures
import json
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict

import config
import db

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"

_CACHE_LOCK = threading.Lock()
_CACHED_BALANCES: Dict[str, Any] = {}
_CACHED_AT = 0.0
CACHE_TTL_SECONDS = 45.0


def _http_get_json(url: str, headers: Dict[str, str], timeout: int = 10) -> Dict[str, Any]:
    hdrs = {"User-Agent": UA, "Accept": "application/json"}
    hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def query_tikhub_balance() -> Dict[str, Any]:
    base = {
        "provider": "tikhub",
        "name": "TikHub（小红书/抖音/微信/知乎）",
        "topup_url": "https://user.tikhub.io/",
        "configured": bool(config.TIKHUB_API_KEY),
        "ok": False,
        "level": "unknown",
        "balance_display": "未配置 Key",
        "sub_text": "在 OPC_TOOLS_ENV 补入 TIKHUB_API_KEY 后自动实时查余额",
        "remaining_num": None,
        "unit": "USD",
    }
    if not config.TIKHUB_API_KEY:
        return base
    last_err = ""
    for host in ("https://api.tikhub.io", "https://api.tikhub.dev"):
        try:
            d = _http_get_json(
                f"{host}/api/v1/tikhub/user/get_user_info",
                {"Authorization": f"Bearer {config.TIKHUB_API_KEY}"},
            )
            ud = d.get("user_data") or {}
            bal = float(ud.get("balance") or 0.0)
            free_c = float(ud.get("free_credit") or 0.0)
            total_usd = round(bal + free_c, 4)
            cny = round(total_usd * config.USD_CNY_RATE, 2)
            # ~19 calls per full T1+T2+T3 set (~$0.15)
            est_runs = int(total_usd / max(0.01, 6 * config.PROVIDER_UNIT_COST["tikhub_usd"]))
            level = "danger" if total_usd < 2.0 else ("warn" if total_usd < 6.0 else "ok")
            base.update({
                "ok": True,
                "level": level,
                "remaining_num": total_usd,
                "balance_display": f"${total_usd:.3f}",
                "sub_text": f"折合 ¥{cny:.2f} · 约可支撑 {est_runs} 次工具运行",
            })
            return base
        except Exception as exc:
            last_err = str(exc)
    base.update({"level": "warn", "balance_display": "查询失败", "sub_text": last_err[:120]})
    return base


def query_bocha_balance() -> Dict[str, Any]:
    base = {
        "provider": "bocha",
        "name": "博查 BochaAI（中文深网搜索）",
        "topup_url": "https://open.bochaai.com/",
        "configured": bool(config.BOCHA_API_KEY),
        "ok": False,
        "level": "unknown",
        "balance_display": "未配置 Key",
        "sub_text": "在 OPC_TOOLS_ENV 补入 BOCHA_API_KEY 后自动实时查余额",
        "remaining_num": None,
        "unit": "CNY",
    }
    if not config.BOCHA_API_KEY:
        return base
    last_err = ""
    for url in ("https://api.bochaai.com/v1/fund/remaining", "https://api.bocha.cn/v1/fund/remaining"):
        try:
            d = _http_get_json(
                url,
                {"Authorization": f"Bearer {config.BOCHA_API_KEY}", "Content-Type": "application/json"},
            )
            rem = float((d.get("data") or {}).get("remaining") or 0.0)
            est_calls = int(rem / max(0.001, config.PROVIDER_UNIT_COST["bocha_cny"]))
            level = "danger" if rem < 10.0 else ("warn" if rem < 35.0 else "ok")
            base.update({
                "ok": True,
                "level": level,
                "remaining_num": round(rem, 2),
                "balance_display": f"¥{rem:.2f}",
                "sub_text": f"约可调博查接口 {est_calls} 次（工具1耗2次/工具2耗5次/工具3耗4次）",
            })
            return base
        except Exception as exc:
            last_err = str(exc)
    base.update({"level": "warn", "balance_display": "查询失败", "sub_text": last_err[:120]})
    return base


def query_tavily_balance() -> Dict[str, Any]:
    base = {
        "provider": "tavily",
        "name": "Tavily（海外/英文搜索）",
        "topup_url": "https://app.tavily.com/home",
        "configured": bool(config.TAVILY_API_KEY),
        "ok": False,
        "level": "unknown",
        "balance_display": "未配置 Key",
        "sub_text": "在 OPC_TOOLS_ENV 补入 TAVILY_API_KEY 后自动实时查余额",
        "remaining_num": None,
        "unit": "credits",
    }
    if not config.TAVILY_API_KEY:
        return base
    try:
        d = _http_get_json(
            "https://api.tavily.com/usage",
            {"Authorization": f"Bearer {config.TAVILY_API_KEY}"},
        )
        acc = d.get("account") or {}
        plan = acc.get("current_plan") or "Plan"
        used = int(acc.get("plan_usage") or (d.get("key") or {}).get("usage") or 0)
        limit = int(acc.get("plan_limit") or 1000)
        paygo = int(acc.get("paygo_usage") or 0)
        rem = max(0, limit - used)
        level = "danger" if rem < 50 else ("warn" if rem < 180 else "ok")
        base.update({
            "ok": True,
            "level": level,
            "remaining_num": rem,
            "used_num": used,
            "limit_num": limit,
            "balance_display": f"剩 {rem} / {limit} 次",
            "sub_text": f"{plan} 套餐 · 已用 {used} 次" + (f" · PayGo {paygo}" if paygo else ""),
        })
        return base
    except Exception as exc:
        base.update({"level": "warn", "balance_display": "查询失败", "sub_text": str(exc)[:120]})
        return base


def query_llm_budget_card() -> Dict[str, Any]:
    """Google Gemini / Dify LLM has no public balance API -> tracked via Owner budget ledger minus real Dify USD."""
    analytics = db.get_cost_analytics()
    spent_usd = float(analytics["totals"]["llm_cost_usd"])
    spent_cny = round(spent_usd * config.USD_CNY_RATE, 2)

    budget_usd_raw = db.get_meta("llm_budget_usd", "")
    budget_note = db.get_meta("llm_budget_note", "")
    updated_at = db.get_meta("llm_budget_updated_at", "")
    baseline_spent_usd = float(db.get_meta("llm_budget_baseline_spent_usd", "0") or 0.0)

    if budget_usd_raw:
        budget_usd = float(budget_usd_raw)
        delta_spent = max(0.0, spent_usd - baseline_spent_usd)
        rem_usd = round(budget_usd - delta_spent, 3)
        rem_cny = round(rem_usd * config.USD_CNY_RATE, 2)
        level = "danger" if rem_usd < 5.0 else ("warn" if rem_usd < 20.0 else "ok")
        return {
            "provider": "llm",
            "name": "Gemini / Dify 大模型额度",
            "topup_url": "https://cloud.dify.ai/",
            "configured": True,
            "ok": True,
            "level": level,
            "remaining_num": rem_usd,
            "balance_display": f"估剩 ${rem_usd:.2f}",
            "sub_text": f"折合 ¥{rem_cny:.2f}（{updated_at[:10]} 校准水位 ${budget_usd:.2f}，之后实耗 ${delta_spent:.3f}）"
            + (f" · {budget_note}" if budget_note else ""),
            "spent_usd": spent_usd,
            "spent_cny": spent_cny,
            "budget_usd": budget_usd,
        }

    return {
        "provider": "llm",
        "name": "Gemini / Dify 大模型额度",
        "topup_url": "https://cloud.dify.ai/",
        "configured": True,
        "ok": True,
        "level": "unknown",
        "remaining_num": None,
        "balance_display": f"已耗 ${spent_usd:.3f}",
        "sub_text": f"折合 ¥{spent_cny:.2f} · Google/Dify 无公开余额接口，可点下方设置当前余额自动扣减",
        "spent_usd": spent_usd,
        "spent_cny": spent_cny,
        "budget_usd": None,
    }


def set_llm_budget(current_balance_usd: float, note: str = "") -> Dict[str, Any]:
    """Record current LLM wallet balance so future Dify runs auto-deduct from it."""
    analytics = db.get_cost_analytics()
    spent_usd = float(analytics["totals"]["llm_cost_usd"])
    db.set_meta("llm_budget_usd", f"{max(0.0, float(current_balance_usd)):.4f}")
    db.set_meta("llm_budget_baseline_spent_usd", f"{spent_usd:.4f}")
    db.set_meta("llm_budget_note", (note or "")[:80])
    db.set_meta("llm_budget_updated_at", db.bj_now())
    return query_llm_budget_card()


def get_all_balances(force: bool = False) -> Dict[str, Any]:
    global _CACHED_BALANCES, _CACHED_AT
    with _CACHE_LOCK:
        if not force and _CACHED_BALANCES and (time.time() - _CACHED_AT) < CACHE_TTL_SECONDS:
            res = dict(_CACHED_BALANCES)
            # Always keep LLM card live
            res["cards"] = [
                query_llm_budget_card() if c["provider"] == "llm" else c
                for c in _CACHED_BALANCES.get("cards", [])
            ]
            return res

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        f_llm = ex.submit(query_llm_budget_card)
        f_tik = ex.submit(query_tikhub_balance)
        f_boc = ex.submit(query_bocha_balance)
        f_tav = ex.submit(query_tavily_balance)
        cards = [f_llm.result(), f_tik.result(), f_boc.result(), f_tav.result()]

    result = {
        "checked_at": db.bj_now(),
        "cards": cards,
    }
    with _CACHE_LOCK:
        _CACHED_BALANCES = result
        _CACHED_AT = time.time()
    return result
