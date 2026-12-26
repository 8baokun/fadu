# -*- coding: utf-8 -*-
"""专家团队编制（角色定义层，参考 LDS-fadu 法律决策专家团）。

每位专家 = key + 名称 + 职责卡（干什么/方法论/交付物）+ 授权工具子集
+ 系统提示词。前端「专家团队」页与 /api/experts 端点直接读本模块渲染
职责卡；编排器按职责卡排班，实现"角色透明"——用户随时能看到
每位专家是干什么的、被授权用什么工具、在本任务里介入多深。

介入深度（weight）→ ReAct 步数上限：core 给最大感知空间，
support 封顶防止辅助角色喧宾夺主（矩阵调度铁律）。
"""
from . import prompts

WEIGHT_LABEL = {"core": "核心承办", "primary": "重要参与",
                "support": "辅助参与", "none": "未介入"}

# 介入深度 → ReAct 最大步数（core 感知最充分；support 简要结论即可）
WEIGHT_MAX_STEPS = {"core": 8, "primary": 6, "support": 4}

EXPERTS = {
    "legal": {
        "key": "legal",
        "name": "法律分析师",
        "tagline": "法律内核：定性、争点、责任与结果预测",
        "duties": [
            "法律关系定性与争点排序",
            "合同条款五阶段深度审查",
            "诉讼/仲裁应对策略与证据评估",
            "最优/常见/最差三档结果预测",
        ],
        "method": "法律分析引擎（十步流程）＋ 合同审查五阶段",
        "deliverable": "分节分报告：事实要点 / 定性争点 / 法律分析 / 结果预测 / 风险清单 / 行动建议",
        "tools": ["get_task", "list_task_files", "get_material_text",
                  "search_regulations", "web_search", "search_knowledge",
                  "recall_case_memory", "save_case_memory"],
        "system": prompts.LEGAL_SYSTEM,
    },
    "regulator": {
        "key": "regulator",
        "name": "法规校验师",
        "tagline": "规范依据：让每条法条现行有效、原文准确",
        "duties": [
            "法条检索与原文要旨核验",
            "效力层级判断（法律>行政法规>地方性法规>规章）",
            "时效性核验与新旧法替代关系",
            "法条竞合处理（特别法/新法优先）",
        ],
        "method": "效力层级核验流程 ＋ 逐条核验标注（✅工具核验 / ⚠️待复核）",
        "deliverable": "分节分报告：规范清单 / 逐条核验 / 新旧法提示 / 依据风险 / 校验结论",
        "tools": ["get_task", "list_task_files", "get_material_text",
                  "search_regulations", "web_search", "search_knowledge",
                  "recall_case_memory"],
        "system": prompts.REGULATOR_SYSTEM,
    },
    "eco": {
        "key": "eco",
        "name": "生态分析师",
        "tagline": "环境耦合：把法律问题放进外部系统里考察",
        "duties": [
            "政治/经济/科技/环境/社会五系统协同扫描",
            "政策与监管环境风险识别",
            "商业可行性与行业惯例影响评估",
            "复杂性/偶然性/不确定性三分法定级",
        ],
        "method": "五系统协同扫描 ＋ 法律环境耦合分析 ＋ 不确定性三分法",
        "deliverable": "分节分报告：环境扫描 / 强耦合路径 / 不确定性分级 / 环境风险 / 决策建议",
        "tools": ["get_task", "list_task_files", "get_material_text",
                  "search_regulations", "web_search", "search_knowledge", "task_stats"],
        "system": prompts.ECO_SYSTEM,
    },
    "reviewer": {
        "key": "reviewer",
        "name": "制度审核师",
        "tagline": "合规制度：制度如何重新界定行为可能性空间",
        "duties": [
            "规章制度五维度审核（版本/意见闭环/衔接/一致性/文字）",
            "上位制度与法规衔接核对",
            "四位一体（法务+合规+内控+风控）体系影响评估",
            "三张清单与三个100%底线检查",
        ],
        "method": "制度五维度审核 ＋ 四位一体/三张清单框架",
        "deliverable": "分节分报告：审核概况 / 五维度结果 / 上位衔接 / 体系影响 / 修改建议",
        "tools": ["get_task", "list_task_files", "get_material_text",
                  "search_regulations", "web_search", "search_knowledge",
                  "recall_case_memory"],
        "system": prompts.REVIEWER_SYSTEM,
    },
}

ORDER = ["legal", "regulator", "eco", "reviewer"]


def get(key: str) -> dict | None:
    return EXPERTS.get(key)


def roster() -> list:
    """专家名册（不含系统提示词全文，供 /api/experts 与前端职责卡）。"""
    return [{k: ex[k] for k in ("key", "name", "tagline", "duties",
                                "method", "deliverable", "tools")}
            for ex in (EXPERTS[k] for k in ORDER)]
