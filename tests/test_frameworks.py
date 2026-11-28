"""Unit tests for the annual summary framework library and v5 validation."""

import unittest

from analysis_agent import AgentError, AnalysisAgent, _extract_json, estimate_request, validate_result
from frameworks import (
    AUTO_FRAMEWORK,
    FRAMEWORKS,
    build_overall_input,
    build_plan_input,
    build_section_input,
    get_framework,
    is_valid_framework_id,
    list_frameworks,
    recommend_frameworks,
    select_chapters,
)


def _sample_works(specs):
    works_meta = []
    summaries = {}
    for idx, (title, date, topics, angle, summary_text) in enumerate(specs, 1):
        wid = f"answer:{idx}"
        works_meta.append({
            "id": wid,
            "title": title,
            "kind": "answer",
            "created_at": 1767225600 + idx * 86400 * 20,
            "published_on": date,
            "likes": idx * 15,
        })
        summaries[wid] = {
            "summary": summary_text,
            "topics": topics,
            "angle": angle,
            "reader_value": "用具体例子帮助读者快速看懂关键脉络。",
            "findings": [{"text": f"细节：{summary_text}", "refs": [{"work_id": wid, "paragraph": "p1"}]}],
        }
    stats = {
        "answers": len(specs),
        "articles": 0,
        "monthly": [{"month": item["published_on"][:7], "answers": 1, "articles": 0} for item in works_meta],
        "topics": [
            {"label": topic, "count": sum(topic in s["topics"] for s in summaries.values())}
            for topic in dict.fromkeys(t for s in summaries.values() for t in s["topics"])
        ],
    }
    stats["topics"].sort(key=lambda item: -item["count"])
    return works_meta, summaries, stats


class FrameworkLibraryTests(unittest.TestCase):
    def test_framework_registry_metadata(self):
        items = list_frameworks()
        self.assertEqual(len(FRAMEWORKS), len(items))
        self.assertTrue(is_valid_framework_id(AUTO_FRAMEWORK))
        self.assertFalse(is_valid_framework_id("nonexistent_framework"))
        for item in items:
            self.assertTrue(item["id"] and item["name"] and item["tagline"] and item["audience"])
            self.assertGreaterEqual(len(item["chapters"]), 4)

    def test_recommend_tech_frontier_for_ai_and_engineering_creator(self):
        works, summaries, stats = _sample_works([
            ("如何评价最新多模态模型架构", "2026-03-10", ["AI模型", "多模态"], "技术拆解", "拆解模型推理与视觉 Token 机制。"),
            ("自研 Agent 工具 Demo 复盘", "2026-05-02", ["Agent", "工程实现"], "工程实践", "用事件触发和系统边界实现跨设备自动执行。"),
            ("国产算力集群训练优化要点", "2026-07-18", ["算力集群", "系统架构"], "技术拆解", "分析显存、通信容错与 Checkpoint 校验。"),
            ("Personal Agent 上下文管理设计", "2026-10-12", ["Agent", "上下文管理"], "工程实践", "讨论用户偏好记忆与 API 集成瓶颈。"),
        ])
        rec = recommend_frameworks(works, summaries, stats)
        self.assertEqual("tech_frontier", rec["recommended_id"])
        self.assertEqual(4, rec["recommended_chapter_count"])

    def test_recommend_life_observer_for_city_and_community_creator(self):
        works, summaries, stats = _sample_works([
            ("给旧小区画一张树荫地图", "2026-04-08", ["城市观察", "社区生活"], "生活观察", "记录小区街道树冠影子与散步路线。"),
            ("周末调查一条街的无障碍通道", "2026-06-15", ["城市观察", "无障碍"], "生活观察", "带卷尺实地核对公交站到街口斜坡。"),
            ("邻里工具借用册的实用细节", "2026-08-21", ["社区生活", "日常实践"], "生活观察", "画配件轮廓方便邻居借还电钻扳手。"),
            ("老街访谈里怎样核对记忆", "2026-10-05", ["城市观察", "老街"], "亲历复盘", "结合老照片与租约核实照相馆搬迁时间。"),
        ])
        rec = recommend_frameworks(works, summaries, stats)
        self.assertEqual("life_observer", rec["recommended_id"])

    def test_recommend_steady_chronicle_for_small_corpus(self):
        works, summaries, stats = _sample_works([
            ("一次短暂的深夜散步随想", "2026-05-01", ["随笔"], "观点思辨", "记录一次放慢脚步后的平静思考。"),
        ])
        rec = recommend_frameworks(works, summaries, stats)
        self.assertEqual("steady_chronicle", rec["recommended_id"])
        self.assertEqual(3, rec["recommended_chapter_count"])
        fw = get_framework("tech_frontier")
        self.assertEqual(3, len(select_chapters(fw, 3)))

    def test_evidence_routing_and_locked_framework_validation(self):
        works, summaries, stats = _sample_works([
            (f"第 {i} 篇方法论拆解", f"2026-{i:02d}-10", ["方法论", "数据分析"], "方法沉淀", "拆解步骤并核对边界条件。" * 10)
            for i in range(1, 8)
        ])
        groups = [
            {
                "kind": "topic",
                "label": "方法论",
                "findings": [
                    {"text": "从早期手工核对演进到可复现流程。", "refs": [{"work_id": "answer:1", "paragraph": "p1"}, {"work_id": "answer:7", "paragraph": "p1"}]}
                ],
            }
        ]
        plan_input = build_plan_input(works, summaries, groups, stats, preferred_framework="deep_craft")
        self.assertEqual("deep_craft", plan_input["locked_framework_id"])
        self.assertEqual(["deep_craft"], [fw["id"] for fw in plan_input["framework_catalog"]])

        # Reject wrong framework when locked
        with self.assertRaises(AgentError):
            validate_result("plan", plan_input, {
                "framework_id": "tech_frontier",
                "framework_reason": "测试错误框架",
                "trend_summary": "趋势",
                "keywords": ["关键词"],
                "sections": [{"id": "a", "heading": "标题"}],
            })

        # Demo agent completes plan -> section -> overall cleanly
        agent = AnalysisAgent({}, "", demo=True)
        plan_out, _ = agent.infer("plan", plan_input)
        self.assertEqual("deep_craft", plan_out["framework_id"])
        self.assertEqual(5, len(plan_out["sections"]))

        fw = get_framework(plan_out["framework_id"])
        sections_written = []
        for idx in range(len(plan_out["sections"])):
            sec_input = build_section_input(fw, plan_out, idx, works, summaries, groups,
                                            max_tokens=4800, estimator=estimate_request)
            self.assertLessEqual(estimate_request(sec_input, "section"), 4800)
            self.assertGreaterEqual(len(sec_input["works"]), 2)
            sec_out, _ = agent.infer("section", sec_input)
            self.assertTrue(sec_out["paragraphs"])
            sections_written.append(sec_out)

        overall_input = build_overall_input(fw, plan_out, sections_written, works, stats,
                                            max_tokens=4200, estimator=estimate_request)
        overall_out, _ = agent.infer("overall", overall_input)
        self.assertTrue(overall_out["title"] and overall_out["preface"] and overall_out["epilogue"])

    def test_build_section_input_packs_multiple_verbose_works_and_groups(self):
        works, summaries, stats = _sample_works([
            (f"深度实测第 {i} 篇：Agent 架构与评测拆解", f"2026-0{i}-15", ["大模型", "Agent", "开源架构"], "技术拆解", "系统拆解模型架构与工程实践。")
            for i in range(1, 7)
        ])
        # Inflate summaries and findings like real LLM outputs (~180 chars per finding, 5 findings each)
        for wid, s in summaries.items():
            s["summary"] = f"这是一篇深度实测长文，系统拆解了端到端架构、边界条件、基准评测与工程取舍，帮助读者快速避坑并建立长期判断框架。({wid})" * 2
            s["reader_value"] = "提供了一套可复现的核对清单与工程实践方法，帮读者看清喧嚣背后的真实能力边界。" * 2
            s["findings"] = [
                {
                    "text": f"发现 {j}：在真实生产负载下对比多套架构方案后，发现核心瓶颈不在参数规模而在调度链路与上下文组织方式，作者给出了逐项复核记录。",
                    "refs": [{"work_id": wid, "paragraph": f"p{j+1}"}],
                }
                for j in range(5)
            ]
        groups = [
            {
                "kind": "topic",
                "label": "Agent",
                "findings": [
                    {
                        "text": "跨半年观察显示作者的关注重心从单模型评测逐步转向端到端执行框架与个人工作流落地。",
                        "refs": [{"work_id": "answer:1", "paragraph": "p1"}, {"work_id": "answer:6", "paragraph": "p1"}],
                    }
                ],
            }
        ]
        fw = get_framework("tech_frontier")
        plan_out = {
            "framework_id": "tech_frontier",
            "trend_summary": "从前沿模型拆解走向工程落地与个人工作流沉淀。",
            "keywords": ["大模型", "Agent", "工程落地"],
            "tone_notes": "克制温暖",
            "sections": [
                {
                    "id": fw.chapters[0].key,
                    "kicker": fw.chapters[0].kicker,
                    "heading": fw.chapters[0].default_heading,
                    "focus": "梳理全年关注演进主线",
                    "key_points": ["早期切入", "中段深入", "年末收束"],
                    "work_ids": [w["id"] for w in works[:5]],
                    "group_labels": ["Agent"],
                }
            ],
        }
        sec_input = build_section_input(
            fw, plan_out, 0, works, summaries, groups,
            max_tokens=5000, estimator=estimate_request,
        )
        self.assertLessEqual(estimate_request(sec_input, "section"), 5000)
        # Must include at least 4 of the 5 assigned verbose works + group synthesis
        self.assertGreaterEqual(len(sec_input["works"]), 4)
        self.assertGreaterEqual(len(sec_input["groups"]), 1)

    def test_extract_json_handles_wrapped_output(self):
        wrapped = '以下是整理好的结果：\n```json\n{"title": "温暖的一年", "ok": true}\n```\n祝好！'
        self.assertEqual({"title": "温暖的一年", "ok": True}, _extract_json(wrapped))
        with self.assertRaises(AgentError):
            _extract_json("completely invalid non-json output")


if __name__ == "__main__":
    unittest.main()
