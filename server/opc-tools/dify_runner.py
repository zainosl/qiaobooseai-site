#!/usr/bin/env python3
"""Async Dify Workflow runner with SSE progress tracking, cost accumulation, and disconnect recovery."""

import concurrent.futures
import json
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

import config
import db
import feishu_client
import report_parser

_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=max(1, config.MAX_CONCURRENT_RUNS),
    thread_name_prefix="dify-worker",
)

EXPECTED_NODES = {"tool1": 14, "tool2": 22, "tool3": 26}


def enqueue_job(job_id: str) -> None:
    _EXECUTOR.submit(_run_job_safe, job_id)


def _run_job_safe(job_id: str) -> None:
    try:
        _execute_job(job_id)
    except Exception as exc:
        db.update_job(
            job_id,
            status="failed",
            progress_stage="云端执行发生异常（本次不扣除额度）",
            error_message=str(exc)[:600],
            finished_at=db.bj_now(),
        )


def _extract_report_text(tool_key: str, outputs: Dict[str, Any]) -> str:
    if not isinstance(outputs, dict):
        return ""
    preferred = config.TOOLS_SPEC[tool_key]["output_var"]
    if outputs.get(preferred):
        return str(outputs[preferred])
    for v in outputs.values():
        if isinstance(v, str) and len(v.strip()) > 100:
            return v
    return ""


def _poll_workflow_run(api_key: str, workflow_run_id: str, max_wait_s: int = 320) -> Optional[Dict[str, Any]]:
    """Fallback recovery if SSE stream drops mid-flight after workflow_run_id is issued."""
    deadline = time.time() + max_wait_s
    url = f"{config.DIFY_API_BASE}/workflows/run/{workflow_run_id}"
    while time.time() < deadline:
        time.sleep(8)
        req = urllib.request.Request(
            url,
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            continue
        st = data.get("status")
        if st in ("succeeded", "failed", "stopped"):
            return data
    return None


def _run_mock(job_id: str, job: Dict[str, Any]) -> None:
    """Fast local end-to-end simulator when DIFY_MOCK_MODE=1 (zero real API cost)."""
    tool_key = job["tool_key"]
    spec = config.TOOLS_SPEC[tool_key]
    nickname = job["nickname"]
    t0 = time.time()

    stages = [
        ("1. 底料解析与路由规划", 22),
        ("2. 多平台真实数据并发采集（小红书/抖音/微信/博查）", 52),
        ("3. 去噪压缩与确定性算账引擎", 74),
        ("4. 深度报告与交接底料生成", 92),
    ]
    nodes: List[Dict[str, Any]] = []
    for title, pct in stages:
        db.update_job(
            job_id,
            status="running",
            progress_stage=f"正在执行：{title}",
            progress_pct=pct,
            nodes_json=json.dumps(nodes, ensure_ascii=False),
        )
        time.sleep(0.55)
        nodes.append({"title": title, "status": "succeeded", "elapsed": 0.55})

    next_label = "工具 2 交接底料包" if tool_key == "tool1" else ("工具 3 交接底料包" if tool_key == "tool2" else "")
    handoff_section = ""
    if next_label:
        handoff_section = f"""
---

## 六、【{next_label}（本地模拟测试底料，可直接一键带入下一关）】

- **船员**：{nickname}
- **锁定切口**：面向 5–15 年资深职场人转一人公司的「能力资产诊断 + 首单陪跑」
- **核心客单与交付**：诊断单 ¥699 + 12 周陪跑营 ¥4,980
- **待下关核验问题**：竞品核心流量来源与月 20 单放量交付瓶颈
"""

    report_md = f"""# {spec['title']}（本地联调演示报告）

> **总结论**：🟢 绿灯通过｜{nickname} 的目标切口具备清晰刚需与差异化壁垒，建议先按最小闭环跑通前 3 笔陌生人订单。

## 一、核心结论与关键判断

- **目标方向**：AI Native 一人公司商业模式预判演示（来源：`{tool_key}`）
- **实采证据参考**：[小红书实采样本参考](https://www.xiaohongshu.com/) · [微信公众号实采样本](https://mp.weixin.qq.com/)
- **风险提醒**：交付周期偏长时需提前设计标准化模板，避免月接单超过 15 单后精力爆仓。

## 二、业务流转与破局路径（Mermaid 流程图测试）

```mermaid
flowchart TD
    A["输入：第1站一页方向卡"] --> B["实采5大平台真实信号"]
    B --> C{{"是否存在硬伤？"}}
    C -->|"无硬伤 · 绿灯"| D["锁定切口 + 输出五步法"]
    C -->|"有硬伤 · 红灯"| E["止损并切换备选方向"]
    D --> F["10分钟真实平台核对 + 发群交作业"]
```

## 五、你的第 2 站标准作业底稿（商业模式五步法）

| 商业模式环节 | 当前方案定型 | 核心抓手与证据 | 10 分钟核对动作 |
|---|---|---|---|
| **1. 精准人群与场景** | 5–15 年资深职场人 / 独立顾问 | 离开平台后不确定如何卖第一单 | 小红书搜 3 个痛点词看评论区 |
| **2. 核心卖点与切口** | 2 小时能力资产诊断 + 1 个优先变现切口 | 区别于纯鸡汤或泛职业规划 | 对比 3 家头部同行报价页 |
| **3. 流量与获客入口** | 公众号深度案例 + 小红书干货卡片 | 强信任高客单转化率更稳 | 拆解 2 篇高赞爆文钩子 |
| **4. 成交与产品阶梯** | 引流体验营 ¥39.9 → 12 周孵化营 | 阶梯信任降低首单阻力 | 核对客单价与竞品区间 |
| **5. 交付与产能边界** | AI 工具标准化底稿 + 真人关键节点校准 | 单人月承接上限提升至 20–30 人 | 测算每周真实可投入小时 |
{handoff_section}
"""
    elapsed = round(time.time() - t0, 2)
    mock_tokens = {"tool1": 28400, "tool2": 50200, "tool3": 81400}.get(tool_key, 30000)
    mock_usd = {"tool1": 0.24, "tool2": 0.46, "tool3": 0.78}.get(tool_key, 0.30)
    mock_pu = config.TOOL_PROVIDER_BLUEPRINT.get(tool_key, {"llm": 2, "tikhub": 4, "bocha": 2, "tavily": 1})
    handoff = report_parser.extract_handoff_pack(tool_key, report_md)
    summary = report_parser.extract_summary(tool_key, report_md)

    db.update_job(
        job_id,
        status="succeeded",
        progress_stage="报告生成完成",
        progress_pct=100,
        nodes_json=json.dumps(nodes, ensure_ascii=False),
        report_md=report_md,
        handoff_pack=handoff,
        summary_json=json.dumps(summary, ensure_ascii=False),
        dify_run_id="mock_" + job_id,
        elapsed_seconds=elapsed,
        total_tokens=mock_tokens,
        total_price_usd=mock_usd,
        provider_usage_json=json.dumps(mock_pu, ensure_ascii=False),
        finished_at=db.bj_now(),
    )
    feishu_client.sync_job_to_feishu(job_id)


def _execute_job(job_id: str) -> None:
    job = db.get_job(job_id)
    if not job:
        return
    if config.DIFY_MOCK_MODE:
        _run_mock(job_id, job)
        return

    tool_key = job["tool_key"]
    api_key = config.DIFY_KEYS.get(tool_key, "")
    if not api_key:
        raise RuntimeError(f"服务器尚未配置 {tool_key} 的 DIFY API Key，请联系助教检查配置。")

    try:
        inputs = json.loads(job.get("inputs_json") or "{}")
    except Exception:
        inputs = {}

    db.update_job(
        job_id,
        status="running",
        progress_stage="已连接 AI 工作流引擎，正在启动第 1 步…",
        progress_pct=8,
    )

    payload = {
        "inputs": inputs,
        "response_mode": "streaming",
        "user": f"opc_{job['nickname']}_{job_id}",
    }
    req = urllib.request.Request(
        f"{config.DIFY_API_BASE}/workflows/run",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        method="POST",
    )

    t0 = time.time()
    workflow_run_id = ""
    nodes_done: List[Dict[str, Any]] = []
    expected_n = EXPECTED_NODES.get(tool_key, 18)
    accum_price_usd = 0.0
    accum_tokens = 0
    provider_counts = {"llm": 0, "tikhub": 0, "bocha": 0, "tavily": 0}
    final_outputs: Dict[str, Any] = {}
    final_status = ""
    final_error = ""
    final_elapsed = 0.0
    final_total_tokens = 0

    try:
        with urllib.request.urlopen(req, timeout=config.DIFY_REQUEST_TIMEOUT) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if not body or body == "[DONE]":
                    continue
                try:
                    ev = json.loads(body)
                except Exception:
                    continue

                etype = ev.get("event") or ""
                if ev.get("workflow_run_id") and not workflow_run_id:
                    workflow_run_id = str(ev["workflow_run_id"])
                    db.update_job(job_id, dify_run_id=workflow_run_id)

                data = ev.get("data") or {}
                if etype == "node_started":
                    title = str(data.get("title") or data.get("node_type") or "处理中")
                    pct = min(94, 10 + int(len(nodes_done) / max(1, expected_n) * 82))
                    db.update_job(
                        job_id,
                        progress_stage=f"正在执行：{title}",
                        progress_pct=pct,
                    )
                elif etype == "node_finished":
                    title = str(data.get("title") or data.get("node_type") or "节点")
                    ntype = str(data.get("node_type") or "").lower()
                    nid = str(data.get("node_id") or "").lower()
                    st = str(data.get("status") or "")
                    el = round(float(data.get("elapsed_time") or 0.0), 1)
                    meta = data.get("execution_metadata") or {}
                    if ntype == "llm":
                        provider_counts["llm"] += 1
                    elif ntype == "http-request":
                        blob = (nid + " " + title).lower()
                        if "bocha" in blob or "博查" in blob:
                            provider_counts["bocha"] += 1
                        elif "tavily" in blob or "海外" in blob:
                            provider_counts["tavily"] += 1
                        else:
                            provider_counts["tikhub"] += 1
                    try:
                        p = float(meta.get("total_price") or 0.0)
                        if p > 0:
                            accum_price_usd += p
                    except Exception:
                        pass
                    try:
                        tk = int(meta.get("total_tokens") or 0)
                        if tk > 0:
                            accum_tokens += tk
                    except Exception:
                        pass
                    nodes_done.append({"title": title, "status": st, "elapsed": el})
                    pct = min(95, 10 + int(len(nodes_done) / max(1, expected_n) * 84))
                    db.update_job(
                        job_id,
                        progress_stage=f"已完成：{title}（{el}s）",
                        progress_pct=pct,
                        nodes_json=json.dumps(nodes_done[-30:], ensure_ascii=False),
                    )
                elif etype == "workflow_finished":
                    final_status = str(data.get("status") or "")
                    final_outputs = data.get("outputs") or {}
                    final_error = str(data.get("error") or "")
                    final_elapsed = float(data.get("elapsed_time") or (time.time() - t0))
                    final_total_tokens = int(data.get("total_tokens") or accum_tokens)
                    break
                elif etype == "error":
                    final_status = "failed"
                    final_error = str(ev.get("message") or data.get("message") or "dify_stream_error")
                    break
    except Exception as stream_exc:
        # Network jitter recovery: if we already got workflow_run_id, poll Dify for completion!
        if workflow_run_id:
            db.update_job(
                job_id,
                progress_stage="网络流短暂波动，正在云端自动重连拉取结果…",
            )
            recovered = _poll_workflow_run(api_key, workflow_run_id)
            if recovered:
                final_status = str(recovered.get("status") or "")
                raw_out = recovered.get("outputs")
                if isinstance(raw_out, str):
                    try:
                        raw_out = json.loads(raw_out)
                    except Exception:
                        raw_out = {}
                final_outputs = raw_out if isinstance(raw_out, dict) else {}
                final_error = str(recovered.get("error") or "")
                final_elapsed = float(recovered.get("elapsed_time") or (time.time() - t0))
                final_total_tokens = int(recovered.get("total_tokens") or accum_tokens)
            else:
                raise RuntimeError(f"流式连接中断且回查超时：{stream_exc}") from None
        else:
            raise RuntimeError(f"连接 Dify API 失败：{stream_exc}") from None

    report_md = report_parser.clean_report_markdown(_extract_report_text(tool_key, final_outputs))
    if final_status not in ("succeeded", "partial-succeeded") and not report_md:
        raise RuntimeError(final_error or f"工作流未成功完成（status={final_status or 'unknown'}）")
    if not report_md:
        raise RuntimeError("工作流返回结果为空，本次不扣除额度，请重试。")

    handoff = report_parser.extract_handoff_pack(tool_key, report_md)
    summary = report_parser.extract_summary(tool_key, report_md)
    elapsed = round(final_elapsed or (time.time() - t0), 2)
    total_tokens = final_total_tokens or accum_tokens
    # Fallback price estimate if Dify didn't emit per-node prices (~$0.0085 per 1k blended Gemini Neon tokens)
    total_price_usd = round(accum_price_usd, 4) if accum_price_usd > 0 else round((total_tokens / 1000.0) * 0.0085, 4)

    # Fallback to blueprint if SSE stream reconnected via poll and missed node events
    if sum(provider_counts.values()) == 0:
        provider_counts = dict(config.TOOL_PROVIDER_BLUEPRINT.get(tool_key, {"llm": 2, "tikhub": 4, "bocha": 2, "tavily": 1}))

    db.update_job(
        job_id,
        status="succeeded",
        progress_stage="报告生成完成",
        progress_pct=100,
        nodes_json=json.dumps(nodes_done[-30:], ensure_ascii=False),
        report_md=report_md,
        handoff_pack=handoff,
        summary_json=json.dumps(summary, ensure_ascii=False),
        dify_run_id=workflow_run_id,
        elapsed_seconds=elapsed,
        total_tokens=total_tokens,
        total_price_usd=total_price_usd,
        provider_usage_json=json.dumps(provider_counts, ensure_ascii=False),
        finished_at=db.bj_now(),
    )

    # Sync result to Feishu Bitable (detail table + master table row)
    feishu_client.sync_job_to_feishu(job_id)


def test_dify_connectivity() -> Dict[str, Any]:
    t0 = time.time()
    if config.DIFY_MOCK_MODE:
        return {"ok": True, "ms": 1, "detail": "当前为本地模拟模式 (DIFY_MOCK_MODE=1)"}
    key = config.DIFY_KEYS.get("tool1") or config.DIFY_KEYS.get("tool2") or config.DIFY_KEYS.get("tool3")
    if not key:
        return {"ok": False, "ms": 0, "detail": "尚未配置 DIFY_TOOL*_API_KEY"}
    req = urllib.request.Request(
        f"{config.DIFY_API_BASE}/parameters",
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return {"ok": resp.status == 200, "ms": round((time.time() - t0) * 1000), "detail": f"{config.DIFY_API_BASE} HTTP {resp.status}"}
    except urllib.error.HTTPError as e:
        return {"ok": e.code in (200, 401, 403), "ms": round((time.time() - t0) * 1000), "detail": f"HTTP {e.code}（网络可达，请核对 Key）"}
    except Exception as exc:
        return {"ok": False, "ms": round((time.time() - t0) * 1000), "detail": str(exc)}
