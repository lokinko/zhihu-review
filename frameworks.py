"""Narrative framework library and trend-matching engine for annual summaries.

This module defines the reusable library of warm, encouraging, trend-aligned
long-form annual summary frameworks for Zhihu creators. Each framework shapes
how a year's works are organized into cohesive chapters, how encouragement is
grounded in concrete details from the author's own writing, and how evidence is
routed to parallel chapter-writing agents.
"""

from collections import Counter
from dataclasses import dataclass
import math
import re


AUTO_FRAMEWORK = "auto"

CONTENT_ANGLES = (
    "技术拆解",
    "工程实践",
    "方法沉淀",
    "生活观察",
    "亲历复盘",
    "观点思辨",
)

WARMTH_CONSTITUTION = (
    "写作总原则：\n"
    "1. 语气温和真诚，像一位认真读完你一整年回答与文章的老朋友，用第二人称「你」娓娓道来。\n"
    "2. 鼓励必须落在真凭实据上：通过具体的例子、动作、改动、比喻、核实过程或替读者多想的一步，让作者看见自己的用心与成长，绝不写空洞口号或模板化彩虹屁。\n"
    "3. 顺着内容趋势展开：把散落在不同月份的作品连点成线，呈现兴趣如何生长、问题如何深化、视角如何延展。\n"
    "4. 严格忠于输入资料：区分作者亲历、转述、举例与设想；不臆测未出现的心情，不捏造未出现的数字或事件；每一段都附精准的原文段落引用。\n"
    "5. 长文有呼吸感：自然段饱满流畅，章节之间彼此呼应、避免重复复述同一篇作品的同一细节，也不把正文写成冰冷的 KPI 报表或条目清单。"
)


@dataclass(frozen=True)
class ChapterBlueprint:
    key: str
    kicker: str
    default_heading: str
    role: str
    writing_guide: str
    evidence_focus: str
    target_paragraphs: tuple[int, int]
    target_chars: str
    required: bool = True


@dataclass(frozen=True)
class NarrativeFramework:
    id: str
    name: str
    tagline: str
    audience: str
    tone_guide: str
    opening_style: str
    closing_style: str
    angle_weights: dict[str, float]
    signal_keywords: tuple[str, ...]
    chapters: tuple[ChapterBlueprint, ...]

    def to_public_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "tagline": self.tagline,
            "audience": self.audience,
            "chapters": [
                {
                    "key": chapter.key,
                    "kicker": chapter.kicker,
                    "default_heading": chapter.default_heading,
                    "role": chapter.role,
                }
                for chapter in self.chapters
            ],
        }


FRAMEWORKS: dict[str, NarrativeFramework] = {
    "tech_frontier": NarrativeFramework(
        id="tech_frontier",
        name="前沿探索录",
        tagline="追踪技术浪潮、拆解底层机制，并在动手与系统思考中沉淀自己的坐标",
        audience="适合持续关注 AI、工程架构、软件工具或前沿技术演进，兼具原理拆解、动手实践与趋势判断的创作者。",
        tone_guide=(
            "肯定作者在高速变化的技术浪潮里保持好奇心与独立判断的定力；"
            "特别看见那些把晦涩机制讲给人听的体贴比喻、亲手做 demo 的行动力，以及从技术参数回到「人的体验与边界」的清醒。"
        ),
        opening_style="从一个最具画面感的技术比喻、产品设想或动手片段切入，点出这一年追随前沿却始终锚定真实问题的创作主线。",
        closing_style="顺着这一年从拆解走向系统与「以人为本」的趋势，送上真诚鼓励：不必追逐每一阵喧嚣，你已经长出了自己的技术判断坐标系。",
        angle_weights={"技术拆解": 3.0, "工程实践": 2.6, "观点思辨": 1.4, "方法沉淀": 1.2},
        signal_keywords=(
            "模型", "AI", "智能体", "Agent", "架构", "代码", "开发", "算力", "系统", "工程",
            "算法", "上下文", "部署", "调试", "API", "demo", "产品", "Coding", "集群", "推理",
            "训练", "芯片", "自动化", "工作流", "开源", "技术", "协议", "离线", "同步", "性能",
        ),
        chapters=(
            ChapterBlueprint(
                key="trend_arc",
                kicker="第一章 · 坐标与脉络",
                default_heading="这一年，你的技术目光一路走向何处",
                role="按时间轴梳理全年关注议题的演进路径，展现从早期的单点好奇到后期系统思考的趋势变化。",
                writing_guide=(
                    "沿发布时间从早到晚串起核心议题的迁移，写清早期在琢磨什么、中途如何延伸、后期又聚焦到哪里。"
                    "用早晚不同作品的具体对象和表达变化作对照，让作者清晰看见自己这一年的认知轨迹。"
                ),
                evidence_focus="chronological",
                target_paragraphs=(2, 4),
                target_chars="420-680字",
                required=True,
            ),
            ChapterBlueprint(
                key="signature_dives",
                kicker="第二章 · 拆解与高光",
                default_heading="把复杂讲明白的那些时刻",
                role="聚焦最具代表性的深度拆解或技术评述，看见作者化繁为简、让读者看懂门道的表达功力。",
                writing_guide=(
                    "挑选最能代表本年功力的深度内容，重点写作者怎样用贴近生活的类比、清晰的结构或关键细节拆开难题。"
                    "真诚指出这种写法帮读者省去了哪些弯路、带来了怎样的理解安全感。"
                ),
                evidence_focus="highlights",
                target_paragraphs=(2, 3),
                target_chars="380-620字",
                required=True,
            ),
            ChapterBlueprint(
                key="builder_craft",
                kicker="第三章 · 动手与笃行",
                default_heading="不止于旁观，也落在真实场景里",
                role="看见作者的工程意识、动手验证、边界考量与务实精神。",
                writing_guide=(
                    "聚焦实操、demo、系统边界、容错或工程取舍相关的段落，写出作者如何把抽象想法放进真实约束里检验。"
                    "鼓励这份脚踏实地的行动力——真正让想法立住的，往往正是这些不显山露水的细节。"
                ),
                evidence_focus="craft_and_value",
                target_paragraphs=(2, 3),
                target_chars="380-600字",
                required=True,
            ),
            ChapterBlueprint(
                key="thinking_shift",
                kicker="第四章 · 跃迁与深意",
                default_heading="从追问技术，到看见技术背后的人",
                role="提炼跨期作品里最动人的视角深化或主题交汇，点出作者自己容易略过的用心。",
                writing_guide=(
                    "寻找跨篇呼应的暗线——例如从关注工具能力转向关注人的偏好、协作体验或长期维护。"
                    "用早晚作品的细节呼应，温柔地提醒作者：你一直在替真实的使用者多想一步。"
                ),
                evidence_focus="topic_evolution",
                target_paragraphs=(2, 3),
                target_chars="360-580字",
                required=False,
            ),
            ChapterBlueprint(
                key="next_horizon",
                kicker="第五章 · 势能与伏笔",
                default_heading="已经长出来的方向，正指向更远的地方",
                role="结合较近期作品里显现出的新问题与新苗头，梳理面向下一年的创作势能。",
                writing_guide=(
                    "立足近期作品已经抛出的真问题与新探索，温和地概括这一年积累下的底座与未完待续的精彩线索，"
                    "为终章的新年寄语做好情绪与逻辑铺垫。"
                ),
                evidence_focus="recent_momentum",
                target_paragraphs=(2, 3),
                target_chars="320-520字",
                required=False,
            ),
        ),
    ),
    "deep_craft": NarrativeFramework(
        id="deep_craft",
        name="深耕方法论",
        tagline="在认准的领域反复打磨，把复杂经验沉淀为清晰可复用的方法与底气",
        audience="适合聚焦少数核心专业议题，擅长问题拆解、实证核对与方法论总结的创作者。",
        tone_guide=(
            "肯定作者耐得住性子、不浮躁的专业定力；"
            "重点看见那些交代前提条件、主动核对例外、把隐性诀窍整理成清晰步骤的体贴与专业尊严。"
        ),
        opening_style="从一个作者反复打磨的核心问题或极具代表性的实证细节起笔，勾勒这一年专注深耕的清晰轮廓。",
        closing_style="肯定持续深耕带来的复利：那些写清楚边界与步骤的文字，正在替无数素未谋面的同行省下反复摸索的时间。",
        angle_weights={"方法沉淀": 3.0, "工程实践": 2.0, "技术拆解": 1.8, "亲历复盘": 1.5},
        signal_keywords=(
            "方法", "步骤", "框架", "分析", "数据", "核对", "复盘", "流程", "原则", "标准",
            "决策", "记录", "报表", "指标", "练习", "模板", "模型", "验证", "策略", "专业",
            "研究", "规律", "体系", "优化", "效率", "案例", "经验", "清单",
        ),
        chapters=(
            ChapterBlueprint(
                key="domain_anchor",
                kicker="第一章 · 主航道",
                default_heading="一年里，你反复回到并打磨的核心命题",
                role="呈现作者全年持续聚焦的核心领域与议题脉络，展示专注带来的累积感。",
                writing_guide=(
                    "梳理核心主题在一年中的延续与展开，说明为什么这些问题值得被一再讨论，"
                    "以及作者在不同时间点为同一类问题补上了哪些新的拼图。"
                ),
                evidence_focus="chronological",
                target_paragraphs=(2, 4),
                target_chars="420-660字",
                required=True,
            ),
            ChapterBlueprint(
                key="method_moments",
                kicker="第二章 · 化繁为简",
                default_heading="把经验做成别人也能复用的工具",
                role="呈现作者提炼方法、拆解步骤、让复杂工作变得可执行的高光时刻。",
                writing_guide=(
                    "选取最见方法论功力的作品细节，写出作者如何从一团乱麻里抽出关键抓手，"
                    "让读者读完就能照着迈出第一步。"
                ),
                evidence_focus="highlights",
                target_paragraphs=(2, 3),
                target_chars="380-600字",
                required=True,
            ),
            ChapterBlueprint(
                key="rigor_and_care",
                kicker="第三章 · 严谨与体贴",
                default_heading="愿意写下边界与例外，是一种难得的温柔",
                role="看见作者不夸大结论、交代前提条件、主动核对反例的严谨习惯。",
                writing_guide=(
                    "挖掘原文里核实数据、保留限制条件、说明失败或例外情况的段落，"
                    "肯定这种诚实与克制如何赢得读者的长期信任。"
                ),
                evidence_focus="craft_and_value",
                target_paragraphs=(2, 3),
                target_chars="360-580字",
                required=True,
            ),
            ChapterBlueprint(
                key="depth_evolution",
                kicker="第四章 · 纵深延展",
                default_heading="同一个问题，后来被你看得更深了",
                role="对照早晚作品的切入角度与解决方式，看见专业视野的拓宽与成熟。",
                writing_guide=(
                    "通过同一主题或相邻主题的前后对比，具体写出关注点、分析尺度或交付对象发生了怎样的升级。"
                ),
                evidence_focus="topic_evolution",
                target_paragraphs=(2, 3),
                target_chars="350-560字",
                required=False,
            ),
            ChapterBlueprint(
                key="compounding_value",
                kicker="第五章 · 长期复利",
                default_heading="你认真写下的每一页，都在慢慢汇成体系",
                role="收束全年的专业沉淀，指向未来可继续生长的方向。",
                writing_guide=(
                    "回顾这一年已经成型的经验资产和近期显现的新切口，温和地鼓励作者继续按自己的节奏沉淀。"
                ),
                evidence_focus="recent_momentum",
                target_paragraphs=(2, 3),
                target_chars="320-520字",
                required=False,
            ),
        ),
    ),
    "life_observer": NarrativeFramework(
        id="life_observer",
        name="烟火观察志",
        tagline="用脚步丈量日常与街巷，在细微处留住生活的秩序、善意与公共温度",
        audience="适合记录城市步行、社区观察、生活实践、手作改造、阅读日常与身边微光的创作者。",
        tone_guide=(
            "温暖细腻、有生活呼吸感；珍视作者愿意弯下腰观察一条街、一张图、一件小物件的耐心，"
            "肯定这些看似琐碎的记录如何真实地照亮了身边的人与公共生活。"
        ),
        opening_style="从一个鲜活的日常画面或随手带上的小物件写起，带作者重新走进这一年用脚步与眼睛留存下来的季节。",
        closing_style="温柔地肯定这份对生活的热爱与体察：世界很大，但愿意认真照顾好眼前八百米的人，总能把日子过出光来。",
        angle_weights={"生活观察": 3.2, "亲历复盘": 2.2, "方法沉淀": 1.6, "工程实践": 1.2},
        signal_keywords=(
            "街道", "步行", "城市", "社区", "小区", "邻里", "日常", "生活", "骑行", "通勤",
            "菜谱", "家庭", "图书馆", "老街", "访谈", "树荫", "无障碍", "工具", "玻璃罐",
            "读书", "笔记", "散步", "季节", "夏天", "雨天", "朋友", "共享", "公共空间",
        ),
        chapters=(
            ChapterBlueprint(
                key="year_footsteps",
                kicker="第一章 · 四季脚步",
                default_heading="这一年，你的目光停驻在哪些具体的地方",
                role="沿时间脉络回看作者走过的街角、解决过的小事与留下的生活观察。",
                writing_guide=(
                    "顺着春夏秋冬或早晚作品的顺序，串起这一年走进过的具体现场——街区、房间、书页或通勤路，"
                    "写出不同阶段里关注点的自然流动。"
                ),
                evidence_focus="chronological",
                target_paragraphs=(2, 4),
                target_chars="420-660字",
                required=True,
            ),
            ChapterBlueprint(
                key="warm_moments",
                kicker="第二章 · 微光时刻",
                default_heading="把普通日子过出章法与人情味",
                role="聚焦最有生活气息与画面感的代表作，看见作者把日常小事做成可爱实践的能力。",
                writing_guide=(
                    "挑出最打动人的生活记录或改造实践，细写其中的小动作、小巧思与真实结果，"
                    "让作者重温那些微小却踏实的成就感。"
                ),
                evidence_focus="highlights",
                target_paragraphs=(2, 3),
                target_chars="380-600字",
                required=True,
            ),
            ChapterBlueprint(
                key="gentle_craft",
                kicker="第三章 · 细微处的用心",
                default_heading="多走一趟、多标一行，都是在悄悄照顾别人",
                role="点出作者自己容易忽略的善意与认真——为邻居、朋友或陌生读者多想的一步。",
                writing_guide=(
                    "抓住原文里反复核对、画轮廓、留备注、考虑老人/路人/后来者处境的具体动作，"
                    "真诚表达这种体贴有多珍贵。"
                ),
                evidence_focus="craft_and_value",
                target_paragraphs=(2, 3),
                target_chars="380-600字",
                required=True,
            ),
            ChapterBlueprint(
                key="widening_lens",
                kicker="第四章 · 推己及人",
                default_heading="从解决自己的小问题，到留下可以共享的线索",
                role="呈现观察视野从个人体验延展到共享、协作与公共关怀的跨期趋势。",
                writing_guide=(
                    "对照早晚不同作品，写出作者如何把个人记录整理成发给朋友的路线、留给社区的清单或可继续追查的笔记。"
                ),
                evidence_focus="topic_evolution",
                target_paragraphs=(2, 3),
                target_chars="350-560字",
                required=False,
            ),
            ChapterBlueprint(
                key="everyday_light",
                kicker="第五章 · 留给明年的光",
                default_heading="认真观察世界的人，总能找到新的线索",
                role="承接近期作品里依然鲜活的好奇与行动，铺垫温暖的新年祝愿。",
                writing_guide=(
                    "落在近期作品留下的余韵和未完的小好奇上，鼓励作者继续保留这份不急不躁的观察力。"
                ),
                evidence_focus="recent_momentum",
                target_paragraphs=(2, 3),
                target_chars="320-520字",
                required=False,
            ),
        ),
    ),
    "polymath_explorer": NarrativeFramework(
        id="polymath_explorer",
        name="跨界星图录",
        tagline="在不同主题之间自由穿梭，用丰沛的好奇心画出独一无二的年度星图",
        audience="适合一年内涉猎多个不同话题、兼具多元视角与跨界联想能力的创作者。",
        tone_guide=(
            "欣赏作者不被单一标签框住的开阔与鲜活；"
            "帮助作者从看似分散的多元创作中，看见那条始终贯通其间的思维底色与独特声音。"
        ),
        opening_style="以「这一年你把好奇心带到了许多不同的路口」入题，用两三处跨度颇大却同样真诚的细节拉开星图。",
        closing_style="鼓励作者继续信任自己的好奇心：看似四散探索的脚印，其实正在彼此照亮，拼出别人替代不了的视野。",
        angle_weights={"观点思辨": 2.5, "生活观察": 2.0, "技术拆解": 1.8, "亲历复盘": 1.8, "方法沉淀": 1.6},
        signal_keywords=(
            "跨界", "多元", "阅读", "设计", "历史", "文化", "社会", "产品", "经济", "心理",
            "艺术", "电影", "旅行", "观察", "比较", "视角", "思考", "创意", "体验", "趋势",
        ),
        chapters=(
            ChapterBlueprint(
                key="interest_map",
                kicker="第一章 · 好奇心版图",
                default_heading="这一年，你的表达抵达了哪些不同的风景",
                role="全景式展开作者这一年的多元主题分布与时间节拍，感受视野的开阔。",
                writing_guide=(
                    "按时间或主题板块自然串起这一年涉猎的不同领域，写清每个方向上让你驻足的具体问题，"
                    "避免写成干巴巴的目录清单，而要写出探索的兴致。"
                ),
                evidence_focus="chronological",
                target_paragraphs=(2, 4),
                target_chars="420-660字",
                required=True,
            ),
            ChapterBlueprint(
                key="cross_sparks",
                kicker="第二章 · 跨界共鸣",
                default_heading="看似无关的话题里，藏着彼此呼应的暗线",
                role="发现不同领域作品之间意想不到的思维共鸣或方法迁移。",
                writing_guide=(
                    "把来自不同主题的作品并置对照，指出它们在观察方式、拆解习惯或价值关怀上的相通之处，"
                    "给作者带来「原来我一直在用同一套眼光看世界」的惊喜感。"
                ),
                evidence_focus="topic_evolution",
                target_paragraphs=(2, 3),
                target_chars="380-620字",
                required=True,
            ),
            ChapterBlueprint(
                key="standout_pieces",
                kicker="第三章 · 各美其美",
                default_heading="在不同切面上，同样真诚的代表瞬间",
                role="致敬不同方向上的高光表达，展现作者驾驭多类话题的能力与诚意。",
                writing_guide=(
                    "挑选跨主题的代表性细节，写出作者切换场景时依然保持的敏锐与诚恳。"
                ),
                evidence_focus="highlights",
                target_paragraphs=(2, 3),
                target_chars="380-600字",
                required=True,
            ),
            ChapterBlueprint(
                key="unified_voice",
                kicker="第四章 · 变中的不变",
                default_heading="换过很多题目，不变的是你说话的温度与分寸",
                role="看见跨主题作品背后稳定不变的个人底色与对读者的善意。",
                writing_guide=(
                    "提炼作者反复展现的表达品质（如尊重事实、善用例子、替人着想），用多篇原文细节加以印证。"
                ),
                evidence_focus="craft_and_value",
                target_paragraphs=(2, 3),
                target_chars="350-560字",
                required=False,
            ),
            ChapterBlueprint(
                key="open_roads",
                kicker="第五章 · 敞开的路口",
                default_heading="带着这份好奇，前方还有更多值得相遇的问题",
                role="盘点近期新萌发的话题火花，为下一年的自由探索送上鼓励。",
                writing_guide=(
                    "从较新的作品中发现正在展开的新兴趣或更融合的表达，温柔鼓励作者继续保持开放。"
                ),
                evidence_focus="recent_momentum",
                target_paragraphs=(2, 3),
                target_chars="320-520字",
                required=False,
            ),
        ),
    ),
    "growth_mentor": NarrativeFramework(
        id="growth_mentor",
        name="同行成长记",
        tagline="坦诚记录亲历、试错与收获，把走过的路变成照亮后来者的微光",
        audience="适合以读书笔记、学习练习、项目复盘、职场/个人成长与经验分享为主线的创作者。",
        tone_guide=(
            "充满陪伴感与鼓励感；特别珍视作者不掩饰最初的笨拙与试错，愿意把「怎么一步步跑通」摊开给别人看的勇气与慷慨。"
        ),
        opening_style="从年初一次真实的尝试或遇到的小阻碍说起，温柔展开这一年在实践中不断校准自我的成长旅程。",
        closing_style="真诚肯定作者这一年的步履：你不仅让自己往前走了一大截，还把路标留给了后面正在摸索的人。",
        angle_weights={"亲历复盘": 3.2, "方法沉淀": 2.4, "生活观察": 1.6, "工程实践": 1.6},
        signal_keywords=(
            "学习", "坚持", "笔记", "读书", "成长", "练习", "试错", "失败", "复盘", "总结",
            "心得", "感悟", "第一次", "踩坑", "习惯", "效率", "团队", "协作", "职场", "经验",
            "提升", "进阶", "建议", "新手", "入门", "版本", "调整", "回顾",
        ),
        chapters=(
            ChapterBlueprint(
                key="journey_arc",
                kicker="第一章 · 走过的一程",
                default_heading="从最初的尝试，到后来渐渐有了章法",
                role="沿时间轴呈现作者一年中从探索、试错到形成习惯的真实轨迹。",
                writing_guide=(
                    "按时间先后讲述作者在不同阶段做了哪些具体尝试、遇到了什么阻碍、又做了哪些调整，"
                    "用真实变化而不是空洞口号写出成长的分量。"
                ),
                evidence_focus="chronological",
                target_paragraphs=(2, 4),
                target_chars="420-660字",
                required=True,
            ),
            ChapterBlueprint(
                key="honest_lessons",
                kicker="第二章 · 坦诚的力量",
                default_heading="愿意写下走过的弯路，本身就很了不起",
                role="肯定作者敢于记录不完美版本、错误假设与反复修正的真诚。",
                writing_guide=(
                    "找出原文中提到最初弄错、碰壁、推翻重来或保留失败记录的细节，"
                    "温柔地告诉作者：正是这份坦诚，让你的分享比「标准答案」更有力量。"
                ),
                evidence_focus="highlights",
                target_paragraphs=(2, 3),
                target_chars="380-600字",
                required=True,
            ),
            ChapterBlueprint(
                key="lantern_moments",
                kicker="第三章 · 为后来者留灯",
                default_heading="你认真记下的细节，会帮别人少走一步弯路",
                role="看见作者的分享如何切实帮助读者、同事或同行。",
                writing_guide=(
                    "聚焦那些写给新手、同事或朋友看的操作说明、提醒与贴心总结，"
                    "点出这份乐于共享的善意所创造的真实价值。"
                ),
                evidence_focus="craft_and_value",
                target_paragraphs=(2, 3),
                target_chars="360-580字",
                required=True,
            ),
            ChapterBlueprint(
                key="habit_persistence",
                kicker="第四章 · 悄然长出的定力",
                default_heading="一次次小小的迭代，正在汇成你的底气",
                role="跨期对照同一习惯或能力的演化，看见持续投入带来的质变。",
                writing_guide=(
                    "用早晚两端的实践细节对照，展现方法如何变得更轻巧、更可持续、更贴合自己。"
                ),
                evidence_focus="topic_evolution",
                target_paragraphs=(2, 3),
                target_chars="350-560字",
                required=False,
            ),
            ChapterBlueprint(
                key="keep_walking",
                kicker="第五章 · 继续向前",
                default_heading="已经走通的路，会稳稳托住你的下一程",
                role="连接近期的新收获与新问题，给来年注满踏实的信心。",
                writing_guide=(
                    "回到较近的作品，看见作者如今处理问题时多出的那份从容，顺势引出温暖寄语。"
                ),
                evidence_focus="recent_momentum",
                target_paragraphs=(2, 3),
                target_chars="320-520字",
                required=False,
            ),
        ),
    ),
    "steady_chronicle": NarrativeFramework(
        id="steady_chronicle",
        name="静水年度信",
        tagline="不以篇数论分量，珍视这一年每一次认真落笔的真诚与余韵",
        audience="通用温暖框架，尤其适合创作节奏从容、作品精炼或主题均衡的创作者。",
        tone_guide=(
            "从容、温柔、有书信感；绝不因作品数量不多而显得单薄或催促高产，"
            "而是细细重读每一篇留下的思考与细节，让作者感受到「每一段认真写下的文字都值得被好好珍藏」。"
        ),
        opening_style="像拆开一封年末长信，先温和回应这一年的写作节拍，再由一处具体而动人的原文细节徐徐展开。",
        closing_style="送上一份没有压力的祝福：创作不必赶路，愿来年你依然只为真正打动自己的问题提笔，写下让自己安心的文字。",
        angle_weights={"观点思辨": 1.6, "生活观察": 1.6, "方法沉淀": 1.6, "亲历复盘": 1.6, "技术拆解": 1.6, "工程实践": 1.6},
        signal_keywords=(),
        chapters=(
            ChapterBlueprint(
                key="year_pulse",
                kicker="第一章 · 这一年的节拍",
                default_heading="在自己的节奏里，认真留下的回响",
                role="顺着时间脉络回看这一年提笔的时刻与关注重心。",
                writing_guide=(
                    "结合作品的发布先后，串联这一年让你愿意坐下来认真写下文字的问题与场景，"
                    "呈现一条清晰而舒展的年度线索。"
                ),
                evidence_focus="chronological",
                target_paragraphs=(2, 3),
                target_chars="380-600字",
                required=True,
            ),
            ChapterBlueprint(
                key="memorable_notes",
                kicker="第二章 · 值得再读的片段",
                default_heading="那些回头再看，依然有分量的思考",
                role="细读最具代表性的内容与亮点细节，放大作者的独特洞察。",
                writing_guide=(
                    "精选几处最有辨识度的论证、例子或观察，用温暖而具体的语言复述它们打动人的地方。"
                ),
                evidence_focus="highlights",
                target_paragraphs=(2, 3),
                target_chars="380-600字",
                required=True,
            ),
            ChapterBlueprint(
                key="quiet_strength",
                kicker="第三章 · 字句间的温度",
                default_heading="藏在表达背后的认真与善意",
                role="看见作者对待问题与读者的真诚态度，给予走心的正向反馈。",
                writing_guide=(
                    "从写作方式、举例习惯、对读者理解成本的照顾切入，点出那些作者自己习以为常、却很可贵的品质。"
                ),
                evidence_focus="craft_and_value",
                target_paragraphs=(2, 3),
                target_chars="350-560字",
                required=True,
            ),
            ChapterBlueprint(
                key="gentle_horizon",
                kicker="第四章 · 蓄力与远方",
                default_heading="线索已经浮现，慢慢走向下一年",
                role="汇总这一年积蓄下的思考方向，自然过渡到写给明年的温暖寄语。",
                writing_guide=(
                    "从近期作品或跨篇呼应的主题里，提炼出正在变得清晰的个人方向，送上克制而笃定的鼓励。"
                ),
                evidence_focus="recent_momentum",
                target_paragraphs=(2, 3),
                target_chars="320-520字",
                required=False,
            ),
        ),
    ),
}


def list_frameworks() -> list[dict]:
    """Return UI/API-friendly metadata for all frameworks in the library."""
    return [framework.to_public_dict() for framework in FRAMEWORKS.values()]


def is_valid_framework_id(value) -> bool:
    return isinstance(value, str) and (value == AUTO_FRAMEWORK or value in FRAMEWORKS)


def get_framework(framework_id: str) -> NarrativeFramework:
    if framework_id not in FRAMEWORKS:
        raise ValueError(f"Unknown framework_id: {framework_id!r}")
    return FRAMEWORKS[framework_id]


def select_chapters(framework: NarrativeFramework, chapter_count: int) -> list[ChapterBlueprint]:
    """Choose an appropriate chapter list for the corpus size without padding."""
    chapters = list(framework.chapters)
    if chapter_count >= len(chapters):
        return chapters
    required = [ch for ch in chapters if ch.required]
    optional = [ch for ch in chapters if not ch.required]
    selected = required[:chapter_count]
    for ch in optional:
        if len(selected) >= chapter_count:
            break
        selected.append(ch)
    order = {ch.key: idx for idx, ch in enumerate(chapters)}
    selected.sort(key=lambda ch: order[ch.key])
    return selected


def recommended_chapter_count(work_count: int) -> int:
    if work_count <= 2:
        return 3
    if work_count <= 5:
        return 4
    return 5


def _topic_diversity(topics: list[dict]) -> float:
    """Return normalized entropy in [0, 1] measuring how spread out topics are."""
    counts = [item["count"] for item in topics if item.get("count", 0) > 0]
    if len(counts) <= 1:
        return 0.0
    total = sum(counts)
    entropy = -sum((c / total) * math.log(c / total) for c in counts)
    return min(1.0, entropy / math.log(len(counts)))


def _corpus_text(works_meta: list[dict], summaries: dict[str, dict]) -> str:
    parts = []
    for work in works_meta:
        parts.append(work.get("title", ""))
        summary = summaries.get(work["id"], {})
        parts.append(summary.get("summary", ""))
        parts.extend(summary.get("topics", []))
        if summary.get("reader_value"):
            parts.append(summary["reader_value"])
        for finding in summary.get("findings", []):
            parts.append(finding.get("text", ""))
    return " ".join(part for part in parts if isinstance(part, str))


def recommend_frameworks(works_meta: list[dict], summaries: dict[str, dict], stats: dict) -> dict:
    """Compute content-trend signals and rank matching frameworks from the library."""
    analyzed_works = [work for work in works_meta if work["id"] in summaries]
    work_count = len(analyzed_works)
    active_months = [
        row["month"]
        for row in stats.get("monthly", [])
        if (row.get("answers", 0) + row.get("articles", 0)) > 0
    ]
    topics = stats.get("topics", [])
    diversity = _topic_diversity(topics)
    top_share = (topics[0]["count"] / max(1, work_count)) if topics else 0.0

    angle_counts = Counter()
    for summary in summaries.values():
        angle = summary.get("angle")
        if isinstance(angle, str) and angle.strip():
            angle_counts[angle.strip()] += 1

    corpus = _corpus_text(analyzed_works, summaries)
    corpus_cf = corpus.casefold()

    scored = []
    for framework in FRAMEWORKS.values():
        score = 0.0
        reasons = []

        # 1. Angle alignment from per-work analysis
        angle_score = 0.0
        for angle, count in angle_counts.items():
            weight = framework.angle_weights.get(angle, 0.0)
            if weight:
                angle_score += weight * (count / max(1, work_count)) * 4.0
        score += angle_score

        # 2. Keyword/domain signal matches
        matched_keywords = []
        for keyword in framework.signal_keywords:
            hits = len(re.findall(re.escape(keyword.casefold()), corpus_cf))
            if hits:
                matched_keywords.append((keyword, hits))
                score += min(3, hits) * 1.15
        if matched_keywords:
            top_kw = "、".join(kw for kw, _ in sorted(matched_keywords, key=lambda x: -x[1])[:4])
            reasons.append(f"内容高频出现「{top_kw}」等线索")

        # 3. Structural trend bonuses
        if framework.id == "polymath_explorer" and len(topics) >= 4 and diversity >= 0.78 and work_count >= 5:
            score += 6.5
            reasons.append("全年主题分布开阔多元")
        if framework.id == "deep_craft" and top_share >= 0.5 and work_count >= 3:
            score += 4.0
            reasons.append("核心议题集中度高，持续深耕")
        if framework.id == "steady_chronicle":
            if work_count <= 2:
                score += 12.0
                reasons.append("作品精炼，适合以从容书信式深读每篇")
            elif work_count <= 4:
                score += 3.5
                reasons.append("节奏舒缓，适合细读每篇分量")
            else:
                score += 1.0

        if angle_counts:
            top_angle = angle_counts.most_common(1)[0][0]
            if framework.angle_weights.get(top_angle, 0.0) >= 2.4:
                reasons.append(f"主要表达形态偏向「{top_angle}」")

        scored.append({
            "id": framework.id,
            "name": framework.name,
            "tagline": framework.tagline,
            "score": round(score, 2),
            "reason": "；".join(reasons) or framework.audience,
        })

    scored.sort(key=lambda item: (-item["score"], item["id"]))
    recommended = scored[0]["id"] if scored else "steady_chronicle"

    dates = sorted(work["published_on"] for work in analyzed_works if work.get("published_on"))
    time_span = f"{dates[0]} 至 {dates[-1]}" if len(dates) >= 2 else (dates[0] if dates else "")

    return {
        "work_count": work_count,
        "answers": stats.get("answers", 0),
        "articles": stats.get("articles", 0),
        "active_months": active_months,
        "time_span": time_span,
        "topic_diversity": round(diversity, 2),
        "dominant_topics": [item["label"] for item in topics[:6]],
        "angle_distribution": dict(angle_counts.most_common()),
        "recommended_id": recommended,
        "recommended_chapter_count": recommended_chapter_count(work_count),
        "candidates": scored,
    }


def _trim(text: str, limit: int) -> str:
    if not isinstance(text, str):
        return ""
    clean = " ".join(text.split())
    return clean if len(clean) <= limit else clean[:limit].rstrip() + "…"


def build_plan_input(
    works_meta: list[dict],
    summaries: dict[str, dict],
    groups: list[dict],
    stats: dict,
    *,
    preferred_framework: str = AUTO_FRAMEWORK,
    max_tokens: int = 3400,
    estimator=None,
) -> dict:
    """Build compact, high-signal input for the Trend Profiling & Outline Planner stage."""
    trend_signals = recommend_frameworks(works_meta, summaries, stats)
    locked = preferred_framework if preferred_framework in FRAMEWORKS else None

    if locked:
        chosen_ids = [locked]
    else:
        chosen_ids = [item["id"] for item in trend_signals["candidates"][:3]]

    chapter_count = trend_signals["recommended_chapter_count"]
    framework_catalog = []
    for fid in chosen_ids:
        fw = FRAMEWORKS[fid]
        chapters = select_chapters(fw, chapter_count)
        cand = next((c for c in trend_signals["candidates"] if c["id"] == fid), {})
        framework_catalog.append({
            "id": fw.id,
            "name": fw.name,
            "tagline": fw.tagline,
            "match_score": cand.get("score", 0),
            "match_hint": _trim(cand.get("reason", ""), 64),
            "chapters": [
                {
                    "id": ch.key,
                    "kicker": ch.kicker,
                    "default_heading": ch.default_heading,
                    "role": _trim(ch.role, 48),
                }
                for ch in chapters
            ],
        })

    ordered_works = sorted(
        (work for work in works_meta if work["id"] in summaries),
        key=lambda item: (item["created_at"], item["id"]),
    )
    work_profiles = []
    for work in ordered_works:
        summary = summaries[work["id"]]
        work_profiles.append({
            "work_id": work["id"],
            "title": _trim(work["title"], 52),
            "kind": work["kind"],
            "published_on": work["published_on"],
            "topics": summary.get("topics", [])[:3],
            "angle": summary.get("angle", ""),
            "summary": _trim(summary.get("summary", ""), 84),
            "reader_value": _trim(summary.get("reader_value", ""), 54),
        })

    # Keep only multi-work groups (cross-period / multi-work synthesis) to avoid repeating single works
    group_briefs = []
    for group in groups:
        cited_works = list(dict.fromkeys(
            ref["work_id"] for finding in group.get("findings", []) for ref in finding.get("refs", [])
        ))
        if len(cited_works) < 2:
            continue
        group_briefs.append({
            "kind": group["kind"],
            "label": group["label"],
            "work_ids": cited_works[:6],
            "finding": _trim(group["findings"][0]["text"], 95) if group.get("findings") else "",
        })
        if len(group_briefs) >= 8:
            break

    payload = {
        "locked_framework_id": locked,
        "recommended_chapter_count": chapter_count,
        "trend_signals": {
            "work_count": trend_signals["work_count"],
            "answers": trend_signals["answers"],
            "articles": trend_signals["articles"],
            "time_span": trend_signals["time_span"],
            "active_months": trend_signals["active_months"],
            "dominant_topics": trend_signals["dominant_topics"],
            "angle_distribution": trend_signals["angle_distribution"],
            "recommended_id": trend_signals["recommended_id"],
        },
        "framework_catalog": framework_catalog,
        "work_profiles": work_profiles,
        "group_briefs": group_briefs,
    }

    # Trim gracefully if a creator has dozens/hundreds of works in one year
    if estimator is not None and estimator(payload, "plan") > max_tokens:
        for item in payload["work_profiles"]:
            item.pop("reader_value", None)
            item["summary"] = _trim(item["summary"], 48)
        while len(payload["group_briefs"]) > 4 and estimator(payload, "plan") > max_tokens:
            payload["group_briefs"].pop()
        if estimator(payload, "plan") > max_tokens and len(payload["work_profiles"]) > 24:
            # Sample chronologically across the full year so early/mid/late trends stay visible
            total = len(payload["work_profiles"])
            step = total / 24
            payload["work_profiles"] = [payload["work_profiles"][int(i * step)] for i in range(24)]

    return payload


def _section_work_order(focus: str, works_meta: list[dict], preferred_ids: list[str]) -> list[dict]:
    """Prioritize works for a chapter according to planner assignment and chapter focus."""
    by_id = {work["id"]: work for work in works_meta}
    ordered = []
    seen = set()
    for work_id in preferred_ids:
        if work_id in by_id and work_id not in seen:
            ordered.append(by_id[work_id])
            seen.add(work_id)

    remaining = [work for work in works_meta if work["id"] not in seen]
    if focus == "recent_momentum":
        remaining.sort(key=lambda w: (-w["created_at"], w["id"]))
    elif focus == "highlights":
        remaining.sort(key=lambda w: (-w.get("likes", 0), -w["created_at"], w["id"]))
    else:
        remaining.sort(key=lambda w: (w["created_at"], w["id"]))

    ordered.extend(remaining)
    return ordered


def build_section_input(
    framework: NarrativeFramework,
    plan_result: dict,
    section_index: int,
    works_meta: list[dict],
    summaries: dict[str, dict],
    groups: list[dict],
    *,
    max_tokens: int = 5000,
    estimator=None,
) -> dict:
    """Assemble a focused, balanced multi-work evidence pack for one chapter-writing Agent."""
    sections_plan = plan_result["sections"]
    section_spec = sections_plan[section_index]
    blueprint = next(
        (ch for ch in framework.chapters if ch.key == section_spec["id"]),
        framework.chapters[min(section_index, len(framework.chapters) - 1)],
    )

    analyzed_works = [work for work in works_meta if work["id"] in summaries]
    dates_map = {work["id"]: work["published_on"] for work in analyzed_works}

    # Keep outline super-compact (no external work titles) to maximize evidence budget and avoid stray citations
    outline_overview = [
        {
            "position": idx + 1,
            "heading": _trim(item["heading"], 28),
            "is_current": idx == section_index,
        }
        for idx, item in enumerate(sections_plan)
    ]

    payload = {
        "framework": {
            "id": framework.id,
            "name": framework.name,
            "tone_guide": _trim(framework.tone_guide, 120),
        },
        "trend_summary": _trim(plan_result.get("trend_summary", ""), 140),
        "keywords": plan_result.get("keywords", [])[:6],
        "tone_notes": _trim(plan_result.get("tone_notes", ""), 120),
        "outline": outline_overview,
        "chapter": {
            "id": section_spec["id"],
            "kicker": section_spec["kicker"],
            "heading": section_spec["heading"],
            "focus": _trim(section_spec["focus"], 100),
            "key_points": [_trim(pt, 50) for pt in section_spec.get("key_points", [])[:4]],
            "writing_guide": _trim(blueprint.writing_guide, 160),
            "target_paragraphs": list(blueprint.target_paragraphs),
            "target_chars": blueprint.target_chars,
        },
        "work_dates": {},
        "works": [],
        "groups": [],
    }

    preferred_work_ids = list(dict.fromkeys(section_spec.get("work_ids", [])))
    preferred_groups = set(section_spec.get("group_labels", []))
    ordered_works = _section_work_order(blueprint.evidence_focus, analyzed_works, preferred_work_ids)

    # Cap at planner-assigned works (3-6) so each chapter stays focused while covering multiple works
    max_works = max(4, min(6, len(preferred_work_ids))) if preferred_work_ids else min(5, len(ordered_works))
    candidate_works = ordered_works[:max_works]
    if blueprint.evidence_focus == "chronological":
        candidate_works.sort(key=lambda w: (w["created_at"], w["id"]))

    # Reserve ~18% headroom for cross-work group syntheses while giving breadth-first priority to works
    work_phase_budget = int(max_tokens * 0.82)

    def under(limit):
        if estimator is None:
            return True
        return estimator(payload, "section") <= limit

    # Pass 1 (Breadth-first): ensure every assigned work gets into the chapter with its core summary & 1st finding
    packed_findings_pool = []
    for work in candidate_works:
        summary = summaries[work["id"]]
        raw_findings = summary.get("findings", [])
        slim_findings = [
            {"text": _trim(f["text"], 140), "refs": f["refs"][:3]}
            for f in raw_findings
            if f.get("refs")
        ]
        entry = {
            "work_id": work["id"],
            "title": _trim(work["title"], 52),
            "kind": work["kind"],
            "published_on": work["published_on"],
            "topics": summary.get("topics", [])[:3],
            "angle": summary.get("angle", ""),
            "summary": _trim(summary.get("summary", ""), 110),
            "reader_value": _trim(summary.get("reader_value", ""), 68),
            "findings": slim_findings[:1],
        }
        payload["works"].append(entry)
        added_date = work["id"] not in payload["work_dates"]
        if added_date:
            payload["work_dates"][work["id"]] = work["published_on"]
        if not under(work_phase_budget) and len(payload["works"]) > 1:
            payload["works"].pop()
            if added_date:
                payload["work_dates"].pop(work["id"], None)
            continue
        packed_findings_pool.append((entry, slim_findings[1:4]))

    # Pass 2 (Depth round-robin): distribute up to 1 additional finding evenly across packed works
    for depth in range(2):
        progressed = False
        for entry, extras in packed_findings_pool:
            if depth >= len(extras):
                continue
            entry["findings"].append(extras[depth])
            if not under(int(max_tokens * 0.90)):
                entry["findings"].pop()
            else:
                progressed = True
        if not progressed:
            break

    # Pass 3 (Cross-work group syntheses): pack multi-work group trends first
    def group_rank(group):
        cited = {ref["work_id"] for f in group.get("findings", []) for ref in f.get("refs", [])}
        multi = 0 if len(cited) >= 2 else 1
        assigned = 0 if group["label"] in preferred_groups else 1
        kind_pref = 0 if (blueprint.evidence_focus == "topic_evolution" and group["kind"] == "topic") else (
            0 if (blueprint.evidence_focus == "chronological" and group["kind"] == "month") else 1
        )
        return (multi, assigned, kind_pref, group["kind"], group["label"])

    ordered_groups = sorted(groups, key=group_rank)
    for group in ordered_groups[:3]:
        if not group.get("findings"):
            continue
        slim_group = {"kind": group["kind"], "label": group["label"], "findings": []}
        payload["groups"].append(slim_group)
        for finding in group["findings"][:2]:
            slim_finding = {"text": _trim(finding["text"], 140), "refs": finding["refs"][:4]}
            new_dates = {
                ref["work_id"]: dates_map[ref["work_id"]]
                for ref in slim_finding["refs"]
                if ref["work_id"] in dates_map and ref["work_id"] not in payload["work_dates"]
            }
            slim_group["findings"].append(slim_finding)
            payload["work_dates"].update(new_dates)
            if not under(max_tokens):
                slim_group["findings"].pop()
                for wid in new_dates:
                    payload["work_dates"].pop(wid, None)
                break
        if not slim_group["findings"]:
            payload["groups"].pop()

    return payload


def build_overall_input(
    framework: NarrativeFramework,
    plan_result: dict,
    sections: list[dict],
    works_meta: list[dict],
    stats: dict,
    *,
    max_tokens: int = 2800,
    estimator=None,
) -> dict:
    """Assemble the editorial cohesion payload for the final overall (preface/epilogue/title) Agent."""
    dates_map = {work["id"]: work["published_on"] for work in works_meta}
    section_digests = []
    work_dates = {}

    for sec in sections:
        paragraphs = sec.get("paragraphs", [])
        refs = []
        seen_ref = set()
        for para in paragraphs:
            for ref in para.get("refs", []):
                key = (ref["work_id"], ref["paragraph"])
                if key not in seen_ref:
                    seen_ref.add(key)
                    refs.append(ref)
                    if ref["work_id"] in dates_map:
                        work_dates[ref["work_id"]] = dates_map[ref["work_id"]]
        first_text = _trim(paragraphs[0]["text"], 160) if paragraphs else ""
        last_text = _trim(paragraphs[-1]["text"], 160) if len(paragraphs) > 1 else ""
        section_digests.append({
            "id": sec["id"],
            "kicker": sec["kicker"],
            "heading": sec["heading"],
            "lead": sec.get("lead", ""),
            "opening_excerpt": first_text,
            "closing_excerpt": last_text,
            "highlight": sec.get("highlight", ""),
            "refs": refs[:6],
        })

    payload = {
        "framework": {
            "id": framework.id,
            "name": framework.name,
            "tagline": framework.tagline,
            "tone_guide": framework.tone_guide,
            "opening_style": framework.opening_style,
            "closing_style": framework.closing_style,
        },
        "trend_summary": plan_result.get("trend_summary", ""),
        "framework_reason": plan_result.get("framework_reason", ""),
        "keywords": plan_result.get("keywords", []),
        "tone_notes": plan_result.get("tone_notes", ""),
        "year_context": {
            "answers": stats.get("answers", 0),
            "articles": stats.get("articles", 0),
            "top_topics": [item["label"] for item in stats.get("topics", [])[:6]],
            "time_span": (
                f"{min(work_dates.values())} 至 {max(work_dates.values())}"
                if work_dates else ""
            ),
        },
        "work_dates": work_dates,
        "sections_written": section_digests,
    }

    if estimator is not None and estimator(payload, "overall") > max_tokens:
        for digest_item in payload["sections_written"]:
            digest_item["opening_excerpt"] = _trim(digest_item["opening_excerpt"], 90)
            digest_item["closing_excerpt"] = _trim(digest_item["closing_excerpt"], 90)
            digest_item["refs"] = digest_item["refs"][:3]

    return payload
