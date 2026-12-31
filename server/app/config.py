"""InterviewBuddy 后端配置。

所有配置来自环境变量或 .env 文件; 生产环境绝不使用默认密码。
"""
import os
import re
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

# 单轮学习聊天的硬上限(秒)。配置项、租约和 LLM 适配层的超时守卫共用同一上限,
# 避免三处各自钳位导致语义漂移。放宽到 30 分钟, 让长文/图解/多轮追问能自然完成。
MAX_STUDY_TIMEOUT_SECONDS = 1800


class ApiCategoryQuota(BaseModel):
    model_config = ConfigDict(extra="forbid")

    burst: int = Field(strict=True, ge=1, le=100000)
    per_minute: int = Field(strict=True, ge=1, le=100000)
    daily: int = Field(strict=True, ge=1, le=10000000)


class ApiRatePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    read: ApiCategoryQuota = ApiCategoryQuota(burst=300, per_minute=1200, daily=100000)
    write: ApiCategoryQuota = ApiCategoryQuota(burst=100, per_minute=300, daily=20000)
    llm: ApiCategoryQuota = ApiCategoryQuota(burst=20, per_minute=60, daily=3000)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # 应用
    debug: bool = False

    # Deployment credentials have no shared fallback.
    database_url: str = ""
    db_echo: bool = False

    # Offline enrollment source only. Runtime authentication never trusts this value.
    api_token: str = ""

    # 统一账号认证与 OAuth 2.0 (v4.7): 未配第三方密钥时对应平台自动静默关闭
    auth_allow_registration: bool = True
    auth_public_origin: str = ""
    auth_session_secret: str = ""
    google_client_id: str = ""
    google_client_secret: str = ""
    wechat_app_id: str = ""
    wechat_app_secret: str = ""
    github_client_id: str = ""
    github_client_secret: str = ""

    # 可选静态托管: 指向前端构建产物目录(如 web/dist), 非空时 app 挂载 /assets 与 SPA 回退。
    static_dir: str = ""
    workspace_token_hashes: dict[str, str] = {}  # legacy migration reference only, never runtime authority
    # 正式个人空间; Demo 仅由显式 X-Workspace: demo 访问。
    default_workspace_slug: str = "personal"
    # 结构化日志 (G1): JSON 输出 + 服务端关联 ID + 按大小轮转。
    # log_file 为空时只输出 stdout(容器日志), 其余项仍保留给显式文件部署。
    # 默认不信任外部 X-Request-ID/X-Trace-ID(保持 E3/F7 反反射安全契约), 仅受信网关显式开启。
    log_level: str = "INFO"
    log_file: str = "logs/interviewbuddy.log"
    log_max_bytes: int = 10 * 1024 * 1024
    log_backup_count: int = 5
    trust_request_id_header: bool = False
    # Deployment-only JSON settings. Daily is a strict UTC+8 calendar-day request cap.
    api_rate_limits: ApiRatePolicy = ApiRatePolicy()

    # LLM 适配(空 = 规则引擎降级模式, 不依赖外部 LLM)
    llm_provider: str = ""          # deepseek | glm | ""(rule)
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_model: str = ""
    # Deployment-only exact scheme/host/port origins for private or HTTP models.
    # Settings API input cannot widen this policy. Empty means public HTTPS only.
    model_local_origins: list[str] = []

    # Operator-declared private billing. Empty prices fail closed, including connection tests.
    private_llm_prices: list[dict] = []
    # Deployment-wide UTC+8 daily cap shared by every private workspace.
    private_llm_daily_budget_cny: str = "100"
    private_llm_max_output_tokens: int = Field(default=12000, ge=1, le=32000)

    # Flash inherits the active connection and model unless explicitly overridden.
    # Default thinking="enabled" enables transparent step-by-step reasoning on hybrid-reasoning
    # models while users can toggle thinking off (`thinking_mode="disabled"`) without compressing depth.
    study_flash_model: str = ""
    study_flash_thinking: Literal["", "enabled", "disabled"] = "enabled"
    study_strong_model: str = ""
    study_strong_base_url: str = ""
    study_strong_api_key: str = ""
    study_strong_provider: str = ""
    study_relay_same_upstream: bool = False
    study_output_budget: int = 48000
    # 单档默认最大输出 token（对齐账本 32K 上限；若模型自身配置了更小的 output_limit 则优先按模型上限走）。
    # reasoning 模型会把思考 token 计入 max_tokens，默认给满 32K 由外层 TurnFuse 统一熔断。
    study_flash_output_tokens: int = Field(default=32000, ge=1, le=32000)
    study_strong_output_tokens: int = Field(default=32000, ge=1, le=32000)
    # 用户可调; 默认给足 30 分钟(上限 MAX_STUDY_TIMEOUT_SECONDS)。
    study_timeout_seconds: int = Field(default=MAX_STUDY_TIMEOUT_SECONDS, ge=1, le=MAX_STUDY_TIMEOUT_SECONDS)
    study_generation_workspace_limit: int = Field(default=4, ge=1, le=100)
    study_generation_global_limit: int = Field(default=12, ge=1, le=100)
    study_generation_eval_workspace_limit: int = Field(default=6, ge=1, le=100)
    study_generation_eval_global_limit: int = Field(default=16, ge=1, le=200)
    study_generation_wait_seconds: float = Field(default=10, gt=0, le=60)
    study_flash_context: int = 64000
    study_strong_context: int = 128000
    # Deployment-declared capabilities. Text and stream are required for chat.
    # Specialist capabilities guide Auto selection when a matching seat is available.
    study_flash_capabilities: list[str] = ["text", "stream"]
    study_strong_capabilities: list[str] = ["text", "stream", "structured_text", "code_reasoning"]
    study_project_roots: dict[str, str] = {}
    # Frozen onto each new AI scan. Streaming may keep working while the model
    # reasons, with a bounded wall-clock deadline independent of scan budgets.
    project_scan_stage_timeout_seconds: int = Field(default=600, ge=180, le=1200)
    # Podcast script generation: wall-clock cutoff and a guard that aborts a
    # stream which never emits a first visible token. Both are user-tunable.
    podcast_script_timeout_seconds: int = Field(default=300, ge=30, le=900)
    podcast_first_content_timeout_seconds: int = Field(default=180, ge=5, le=600)
    # Study chat: legacy attempt-timeout setting (currently bounded at 180s by
    # checkpoint resume) and stream-idle / first-content guard (180s for slow-TTFT
    # reasoning models; TurnFuse resets this timer on every SSE delta). The overall
    # turn deadline (study_timeout_seconds) stays the outer bound.
    study_attempt_timeout_seconds: int = Field(default=360, ge=10, le=MAX_STUDY_TIMEOUT_SECONDS)
    study_first_content_timeout_seconds: int = Field(default=180, ge=5, le=600)

    # 评分引擎
    scorer_model_version: str = "rule-v1"

    # 统一后台持久任务队列并发控制 (F2): 默认 1 保障 2C2G 单机成本安全；
    # 水平扩容时可调大 worker_max_concurrency (>1) 并可选配置单工作区上限。
    worker_max_concurrency: int = Field(default=1, ge=1, le=64)
    worker_workspace_max_concurrency: int = Field(default=0, ge=0, le=32)

    # 受控代码执行沙箱 (R2) + MCP 工具协议边界与深挖子代理 (R3)
    sandbox_enabled: bool = False
    sandbox_docker_image: str = "python:3.12-slim"
    sandbox_warm_pool_size: int = Field(default=2, ge=0, le=4)
    sandbox_max_concurrent: int = Field(default=2, ge=1, le=4)
    sandbox_memory_limit: str = "128m"
    sandbox_cpus: str = "0.5"
    sandbox_pids_limit: int = Field(default=32, ge=8, le=128)
    sandbox_timeout_seconds: float = Field(default=5.0, ge=0.5, le=15.0)
    mcp_tool_timeout_seconds: float = Field(default=20.0, ge=1.0, le=60.0)
    mcp_circuit_failure_threshold: int = Field(default=5, ge=1, le=20)
    mcp_circuit_recovery_seconds: float = Field(default=15.0, ge=1.0, le=300.0)
    subagent_deep_dive_timeout_seconds: float | None = Field(default=None, ge=5.0, le=MAX_STUDY_TIMEOUT_SECONDS)
    subagent_max_concurrent: int = Field(default=3, ge=1, le=16)

    # RSI 100% 异步在线评判引擎 (M2/M5): 独立异构裁判配置与异常防刷三闸保险丝
    rsi_online_judge_enabled: bool = True
    rsi_judge_provider: str = ""
    rsi_judge_model: str = ""
    rsi_judge_base_url: str = ""
    rsi_judge_api_key: str = ""
    rsi_judge_hourly_max_calls: int = Field(default=500, ge=1, le=50000)
    rsi_judge_daily_max_tokens: int = Field(default=5_000_000, ge=10_000, le=500_000_000)
    rsi_judge_output_limit: int = Field(default=4096, ge=256, le=16384)

    # 公开内容发布(GitHub 内容仓库, 独立于本地私人数据系统)
    github_api_url: str = "https://api.github.com"
    github_token: str = ""                          # 环境变量 GITHUB_TOKEN(gh auth token)
    gitcode_token: str = ""                         # 环境变量 GITCODE_TOKEN(gitcode 个人访问令牌)
    # 可选全网搜索提供方(空 = 降级为免 Key 的 GitHub 公开仓库搜索)
    bocha_api_key: str = ""
    tavily_api_key: str = ""
    brave_search_api_key: str = ""
    searxng_base_url: str = ""
    # web_search 防滥用护栏(单轮上限 / 进程内分钟与日配额 / 归一化查询缓存 TTL)
    web_search_max_calls_per_turn: int = Field(default=2, ge=1, le=5)
    web_search_per_minute_limit: int = Field(default=5, ge=1, le=120)
    web_search_daily_limit: int = Field(default=30, ge=1, le=5000)
    web_search_cache_ttl_seconds: int = Field(default=900, ge=0, le=86400)
    portal_target_repo: str = "Lueyu/agent-interview"   # 内容仓库 owner/repo
    portal_base_branch: str = "master"              # 发布目标默认分支
    portal_content_dir: str = "portal/content"      # 仓库内内容目录

    @field_validator("workspace_token_hashes")
    @classmethod
    def validate_workspace_tokens(cls, value):
        if any(not slug.strip() or not re.fullmatch(r"[0-9a-f]{64}", digest) for slug, digest in value.items()):
            raise ValueError("Expected workspace slugs with lowercase SHA-256 token digests")
        if len(set(value.values())) != len(value):
            raise ValueError("Each workspace needs a distinct token")
        return value

    @property
    def public_writes_enabled(self) -> bool:
        """本轮固定本地模式。环境变量、DB 规则和旧 token 均不能开启公开写入。"""
        return False

    @property
    def evolution_activation_enabled(self) -> bool:
        """保留候选/历史版本, 但不启用或消费自适应策略。"""
        return False

    def require_secure_personal_startup(self) -> None:
        """Pure preflight: no database, filesystem or network side effects."""
        require_secret(self.api_token, "API_TOKEN", minimum=32)
        try:
            url = make_url(self.database_url)
            valid = url.drivername == "postgresql+asyncpg" and url.username and url.host and url.database
            password = url.password or ""
        except Exception:
            raise RuntimeError("DATABASE_URL must be an explicit PostgreSQL asyncpg URL") from None
        if not valid:
            raise RuntimeError("DATABASE_URL must be an explicit PostgreSQL asyncpg URL")
        require_secret(password, "DATABASE_URL credential", minimum=24)


def require_secret(value: str, field: str, *, minimum: int) -> None:
    # This catches known defaults and placeholders, not a claim to measure entropy.
    placeholders = ("ib-dev-token", "interviewbuddy_dev", "cp-dev-token", "careerpilot_dev", "postgres", "password", "changeme",
                    "change-me", "replace", "example", "your-", "your_", "test-token")
    periodic = any(value == (value[:size] * ((len(value) + size - 1) // size))[:len(value)]
                   for size in range(1, min(17, len(value) // 2 + 1)))
    sequences = ("0123456789", "1234567890", "abcdefghijklmnopqrstuvwxyz",
                 "abcdefghijklmnopqrstuvwxyz0123456789", "qwertyuiopasdfghjklzxcvbnm")
    sequential = any(value.lower() in repeated for sequence in sequences
                     for repeated in (sequence * 8, sequence[::-1] * 8))
    if (len(value) < minimum or not value.isascii() or any(char.isspace() for char in value)
            or periodic or sequential
            or len(set(value)) < 8 or any(word in value.lower() for word in placeholders)):
        raise RuntimeError(f"{field} requires a unique random secret of at least {minimum} characters; run personal_credentials.py init or configure existing credentials")


@lru_cache
def get_settings() -> Settings:
    env_file = os.environ.get("INTERVIEWBUDDY_ENV_FILE") or os.environ.get("CAREERPILOT_ENV_FILE") or ".env"
    return Settings(_env_file=env_file)
