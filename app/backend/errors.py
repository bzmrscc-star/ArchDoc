"""领域异常。

设计目的：让上层能区分「可重试的失败」与「不可重试的失败」，
这是 SRS 4.2 可靠性约束「单模块失败不得导致整体任务崩溃」的实现基础。
"""
from __future__ import annotations


class ArchDocError(Exception):
    """所有业务异常的基类。"""

    retryable = False
    code = "archdoc_error"


class RepoAccessError(ArchDocError):
    """仓库不可读 / 克隆失败（F-1-01）。不可重试，需使用者修正路径或凭据。"""

    code = "repo_access"


class RepoTooLargeError(ArchDocError):
    """规模超出上限（SRS 2.2 性能约束），需收窄目录范围。"""

    code = "repo_too_large"


class UnstructuredRepoError(ArchDocError):
    """无结构的散文件堆，分区质量不可保证（SRS 2.3 假设 1）。"""

    code = "unstructured_repo"


class ContractViolation(ArchDocError):
    """探索 Agent 输出不符合结构化契约（F-3-02）。可重试。"""

    retryable = True
    code = "contract_violation"

    def __init__(self, message: str, *, field: str | None = None):
        super().__init__(message)
        self.field = field


class LLMUnavailableError(ArchDocError):
    """模型服务不可达（SRS 2.3 假设 2）。降级为「仅静态分析」模式。"""

    code = "llm_unavailable"


class LLMResponseError(ArchDocError):
    """模型返回非法内容（SRS 4.2：须有兜底解析与重试）。可重试。"""

    retryable = True
    code = "llm_response"


class ZoneTimeoutError(ArchDocError):
    """单模块区探索超时（SRS 4.1）。可重试。"""

    retryable = True
    code = "zone_timeout"


class TaskAborted(ArchDocError):
    """使用者中止任务。不是错误，是正常终止路径。"""

    code = "task_aborted"


class BudgetExceeded(ArchDocError):
    """成本超出预算（SRS 2.2 成本约束）。"""

    code = "budget_exceeded"
