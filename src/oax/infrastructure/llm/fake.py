"""시험용 가짜 LLM 어댑터(D11: LLM을 쓰는 단계의 시험은 가짜 어댑터로만 한다).

정해 둔 결과를 받은 차례대로 돌려주고, 받은 요청을 남긴다. 호출 수는 `requests`의 길이로 센다.
실제 CLI를 부르지 않으므로 `llm_runs`에 남기지 않는다.
"""

from collections import deque
from collections.abc import Iterable

from oax.infrastructure.llm.adapter import LlmCallError, LlmRequest, StructuredOutput


class FakeLlmAdapter:
    def __init__(self, outcomes: Iterable[StructuredOutput | LlmCallError]) -> None:
        """outcomes: 호출 차례마다 돌려줄 구조화 출력, 또는 그 호출에서 낼 실패."""
        self._remaining_outcomes = deque(outcomes)
        self.requests: list[LlmRequest] = []

    def run(self, request: LlmRequest) -> StructuredOutput:
        self.requests.append(request)
        if not self._remaining_outcomes:
            # 시험이 정해 둔 것보다 많이 불렀다. 호출 실패로 바꾸면 시험이 그 차이를 놓친다.
            call_number = len(self.requests)
            raise AssertionError(
                f"가짜 LLM 어댑터에 남은 결과가 없다: {call_number}번째 호출({request.purpose})"
            )
        outcome = self._remaining_outcomes.popleft()
        if isinstance(outcome, LlmCallError):
            raise outcome
        return outcome
