from ..core.interfaces import ModelGateway
from ..core.models import AgentResult, ExpertSpec, ModelRequest, Task
from ..context import context_request


class ExpertRuntime:
    """Run one worker request with the latest revision feedback."""

    def __init__(self, gateway: ModelGateway) -> None:
        self.gateway = gateway

    def execute(self, expert: ExpertSpec, task: Task) -> AgentResult:
        prompt = task.prompt
        if task.feedback:
            prompt += f"\n\nReviewer feedback to address: {task.feedback}"
        bundle = getattr(task, "parent_context", None)
        if bundle is None:
            request = ModelRequest(
                model=expert.model,
                system=expert.system_prompt or f"You are the {expert.role} expert.",
                prompt=prompt,
            )
        else:
            request = context_request(task, bundle, model=expert.model,
                system=expert.system_prompt or f"You are the {expert.role} expert.", feedback=True)
        response = self.gateway.generate(request)
        return AgentResult(
            task_id=task.id,
            expert_id=expert.id,
            output=response.text,
            usage=response.usage,
        )
