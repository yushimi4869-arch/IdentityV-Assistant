from __future__ import annotations

from time import monotonic

from app.context import AutomationContext
from core.enums import TaskFinishReason
from tasks.base import AutomationTask, TaskControl
from tasks.login_routine import LoginRoutineRunner
from tasks.ui_automation import TaskCancelled


class BattleClaimTask(AutomationTask):
    """Standalone task that claims daily 3-match battle rewards."""

    task_id = "battle_claim"

    async def run(self, ctx: AutomationContext, control: TaskControl) -> TaskFinishReason:
        try:
            runner = LoginRoutineRunner(ctx, control, monotonic() + 90)
            result = await runner.run_battle_stats_only(return_home=True)
        except TaskCancelled:
            return TaskFinishReason.USER_STOPPED
        level = (
            "info"
            if result.status in ("done", "skipped_already", "not_ready")
            else "warning"
        )
        await ctx.emit(
            "log",
            level=level,
            source=self.task_id,
            message=f"对局奖励领取：{result.status} {result.message}".strip(),
            data={"important": True},
        )
        return TaskFinishReason.COMPLETED
