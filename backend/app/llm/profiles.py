"""Which profile each task uses (M01 D9, D11).

A profile (Fast, Balanced, Quality) is a quality/cost tier. The session's
``ModelConfig`` says which model each profile uses; by default it is one model
for all three. Routing is static: a task always uses the same profile, and the
gateway never picks another model at run time.
"""

from app.llm.contracts import Profile, Task

TASK_PROFILES: dict[Task, Profile] = {
    "baseline_response": "balanced",
    # M02 D8: the structured decision is a small, fast call; the reply is Balanced.
    "decision": "fast",
    "response": "balanced",
    "judge": "quality",
    # M03 D5, A9: the phase summary is a structured call on the session's Fast model.
    "summary": "fast",
    # M06 A7: every report call.
    "report_criterion_eval": "quality",
    "report_single_pass_eval": "quality",
    "report_synthesis": "quality",
}


def profile_for(task: Task) -> Profile:
    return TASK_PROFILES[task]
