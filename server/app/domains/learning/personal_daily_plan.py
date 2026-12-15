from datetime import date, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import LearningTask
from app.models.learning_feedback import LearningActivity, LearningGoal
from app.models.study_chat import StudySession
from app.models.study_practice import StudyPractice
from app.platform.i18n.core import request_language

from app.domains.learning.sprint_curriculum import sprint_blocks
from app.domains.learning.daily_plan import PlanItem, build_plan as schedule_plan

LOCAL_TIME = timezone(timedelta(hours=8))
DEFAULT_DEADLINE = date(2027, 2, 1)

MODULES = (
    ('baseline', '起点与目标', 'Agent、工作流与普通对话', '给同一个客服请求画三种处理流程，指出哪一步需要模型决策'),
    ('python', '基础', 'Python、HTTP 与 JSON', '写一个读入 JSON 并请求模拟服务的小程序，展示正常和错误响应'),
    ('llm', '基础', '消息结构与结构化输出', '写出系统、用户、工具三类消息，验证缺字段与类型错误会被拒绝'),
    ('stream', '基础', '流式输出与取消', '演示收到首个响应片段、用户主动取消和正常结束三种情况，记录各自的界面状态'),
    ('tools', '基础', '工具调用与执行循环', '实现工具调用循环，展示成功、工具失败和达到步数上限的记录'),
    ('workflow', '动手构建', '状态、分支与人工确认', '画出状态迁移图，演示流程暂停后恢复且副作用只执行一次'),
    ('rag', '动手构建', '检索与引用', '做一个文档问答流程，展示有来源、无来源和来源冲突三个用例'),
    ('context', '动手构建', '上下文与记忆', '制定上下文保留规则，用对话回放演示旧信息失效后如何处理'),
    ('persist', '动手构建', '运行状态与持久化', '记录一次执行的输入、步骤和结果，在模拟中断后从正确的步骤恢复'),
    ('eval', '工程进阶', '评估与可观测', '准备五个测试用例，记录成功率、失败类别和调整前后的对比'),
    ('async', '工程进阶', '异步任务与并发限制', '用两种负载运行模拟任务队列，记录并发上限、积压和任务超时行为'),
    ('reliability', '工程进阶', '超时、重试与幂等', '模拟超时或重复提交，展示操作不会重复落库并记录重试上限'),
    ('safety', '工程进阶', '权限与运行边界', '写一份权限表，演示拒绝、人工确认和通过三个分支'),
    ('cost', '工程进阶', '模型选型、延迟与成本', '对两个模型配置制定相同的测试集，写出质量、延迟和预算的取舍依据'),
    ('portfolio', '面试演练', '项目演示与可复现证据', '整理一个可运行的最小演示，记录运行命令、预期输出及一个已知限制'),
    ('design', '面试演练', '端到端 Agent 系统设计', '在白板上给出执行、数据、评估和故障恢复流程，解释两项取舍'),
    ('incident', '面试演练', '故障复盘与深挖追问', '把一次模拟故障讲成可验证的复盘，说明现象、证据、修复和预防指标'),
    ('interview', '面试演练', '项目讲述与模拟面试', '完成一次限时模拟面试，复盘两项失分并写出改进答案'),
)


def curriculum() -> list[PlanItem]:
    result = []
    for key, stage, topic, artifact in MODULES:
        drills = (
            ('explain', '理解', 20, f'用自己的话解释「{topic}」，给出一个适用及一个不适用的场景。'),
            ('practice', '实践', 35, f'{artifact}。保存代码、流程图或答题记录。'),
            ('transfer', '迁移', 25, f'换一个业务场景独立应用「{topic}」，说明一项权衡和一条验证方法。'),
            ('review', '回顾', 20, f'不看资料，用 2 分钟回答「{topic}」的面试提问并记录一条待改进之处。'),
        )
        for suffix, label, minutes, criteria in drills:
            result.append(PlanItem(f'{key}:{suffix}', f'{label}：{topic}', stage, 'curriculum', minutes, criteria))
    return result


async def load_plan_items(session: AsyncSession, workspace_id: int) -> list[PlanItem]:
    goals = (await session.scalars(select(LearningGoal).where(LearningGoal.workspace_id == workspace_id)
                                    .order_by(LearningGoal.id))).all()
    by_task = {goal.source_task_id: goal for goal in goals if goal.source_task_id is not None}
    tasks = (await session.scalars(select(LearningTask).where(LearningTask.workspace_id == workspace_id)
                                    .order_by(LearningTask.id))).all()
    items = []
    for task in tasks:
        goal = by_task.get(task.id)
        completed_on = task.completed_at.astimezone(LOCAL_TIME).date().isoformat() if (
            task.status == LearningTask.STATUS_DONE and task.completed_at) else None
        if not completed_on and (task.status == LearningTask.STATUS_DONE or
                                goal and goal.status in {'PAUSED', 'WITHDRAWN', 'NEEDS_REVIEW'}):
            continue
        items.append(PlanItem(
            f'task:{task.id}', task.title, '当前学习目标' if task.kind != 'RETEST' else '延迟复测',
            'retest' if task.kind == 'RETEST' else 'goal' if goal else 'task', task.est_minutes or 25,
            task.acceptance or (goal.target_behavior if goal else '完成任务中的要求，并在任务页保存结果。'),
            task_id=task.id, goal_id=goal.id if goal else None,
            due=task.due_date.isoformat() if task.due_date else None, completed_on=completed_on,
            verification=goal.verification if goal else None,
        ))
    standalone = [goal for goal in goals if goal.source_task_id is None and goal.status == 'ACTIVE']
    if not standalone:
        return items

    # A lesson may have both an explanation and a quiz. Follow the actual
    # activity, never a session ID copied into historical JSON metadata.
    rows = await session.execute(
        select(LearningActivity.goal_id, StudyPractice.kind, StudyPractice.session_id, StudyPractice.card_id)
        .join(StudyPractice, StudyPractice.id == LearningActivity.id)
        .join(StudySession, StudySession.id == StudyPractice.session_id)
        .where(LearningActivity.workspace_id == workspace_id, StudyPractice.workspace_id == workspace_id,
               StudySession.workspace_id == workspace_id)
        .order_by(LearningActivity.id)
    )
    practices = {row.goal_id: row for row in rows}
    english = request_language() == 'en'
    for goal in standalone:
        practice = practices.get(goal.id)
        stage, criteria = '当前学习目标', goal.target_behavior
        if practice and practice.kind == 'explain':
            stage = 'Explain' if english else '解释练习'
            criteria = 'Explain how it works and when to use it in your own words.' if english else '用自己的话说明关键机制和适用条件。'
        elif practice and practice.kind == 'quiz':
            stage = 'Quiz' if english else '随堂测验'
            if practice.card_id:
                criteria = 'Answer the flashcard and check what you missed.' if english else '回答复习卡上的问题，核对遗漏的要点。'
            else:
                criteria = 'Give an example and explain when it applies.' if english else '给出具体例子，说明它何时适用。'
        items.append(PlanItem(
            f'goal:{goal.id}', goal.target_behavior, stage, 'goal', 25, criteria,
            goal_id=goal.id, verification=goal.verification,
            study_session_id=practice.session_id if practice else None,
        ))
    return items


def build_plan(state: dict, today: date, existing: list[PlanItem], *, reschedule: bool = False,
               capture_baseline: bool = False) -> dict:
    return schedule_plan(state, today, existing, reschedule=reschedule, capture_baseline=capture_baseline,
                         curriculum=curriculum(), sprint=sprint_blocks())
