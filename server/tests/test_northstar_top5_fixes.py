"""Regression unit tests for Top-5 real product/Agent bugs uncovered by Tier-1 North-Star DEV baseline."""
from __future__ import annotations

from pathlib import Path

from app.ai.harness.tools.prompts import agent_tools_prompt
from app.config import Settings
from app.domains.config_control.llm_runtime import OUTPUT_BUDGET_PRESETS
from app.domains.study.authorized_folder import redact_folder_text
from app.domains.study.coach_contract import DUAL_MODE_COACH_CONTRACT_EN, DUAL_MODE_COACH_CONTRACT_ZH
from app.domains.study.teaching_tools.registry import visual_tools_prompt
from app.platform.i18n.core import message as localized_message


def test_authorized_folder_redactor_preserves_code_while_redacting_real_secrets() -> None:
    sample_code = (
        'DEFAULT_TIMEOUT_MS = 38\n'
        'MAX_BURST_TOKENS = 200\n'
        'max_tokens = 4096\n'
        'def acquire_with_fencing(self, key: str, ttl_ms: int = 5000):\n'
        '    token = self.redis.incr(f"fence:{key}")\n'
        '    api_key = os.getenv("OPENAI_API_KEY")\n'
        '    ok = self.redis.set(key, str(token), nx=True, px=ttl_ms)\n'
        '    return bool(ok), int(token)\n'
        'OPENAI_API_KEY = "sk-proj-1234567890abcdef123456"\n'
        'APP_SECRET = "super_real_secret_value_999"\n'
        'GITHUB_TOKEN=ghp_1234567890abcdefghij123456\n'
        'ACCESS_TOKEN = "live_access_token_abcdef12345"\n'
        'PASSWORD=my_prod_password_123\n'
        'DATABASE_URL=postgresql://admin:hunter2@db.internal:5432/prod\n'
        'auth = "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.sig_abcdef123456"\n'
    )
    scrubbed = redact_folder_text(sample_code)

    # Normal code constants and expressions MUST NOT be corrupted
    assert "MAX_BURST_TOKENS = 200" in scrubbed
    assert "max_tokens = 4096" in scrubbed
    assert 'token = self.redis.incr(f"fence:{key}")' in scrubbed
    assert 'api_key = os.getenv("OPENAI_API_KEY")' in scrubbed

    # Real hardcoded secrets and credentials MUST be strictly redacted
    assert "sk-proj-1234567890abcdef123456" not in scrubbed
    assert "super_real_secret_value_999" not in scrubbed
    assert "ghp_1234567890abcdefghij123456" not in scrubbed
    assert "live_access_token_abcdef12345" not in scrubbed
    assert "my_prod_password_123" not in scrubbed
    assert "hunter2" not in scrubbed
    assert "eyJhbGciOiJIUzI1NiJ9" not in scrubbed


def test_prompts_and_skill_directives_enforce_readonly_calibration_and_zero_fabrication() -> None:
    p_with_proj = agent_tools_prompt("zh-CN", include_project_tools=True)
    p_no_proj = agent_tools_prompt("zh-CN", include_project_tools=False)
    for txt in (p_with_proj, p_no_proj):
        assert "千万不要修改我的任何系统设置或记忆" in txt
        assert "严禁调用任何写工具" in txt

    assert "UNKNOWN" in DUAL_MODE_COACH_CONTRACT_ZH
    assert "pass^k" in DUAL_MODE_COACH_CONTRACT_ZH
    assert "[X%]" in DUAL_MODE_COACH_CONTRACT_ZH
    assert "UNKNOWN" in DUAL_MODE_COACH_CONTRACT_EN
    assert "pass^k" in DUAL_MODE_COACH_CONTRACT_EN

    # Keep coach_contract.py strictly within architecture boundary (<= 550 lines)
    study_dir = Path(__file__).resolve().parents[1] / "app" / "domains" / "study"
    coach_lines = len((study_dir / "coach_contract.py").read_text(encoding="utf-8").splitlines())
    assert coach_lines <= 550, f"coach_contract.py exceeded 550-line cap: {coach_lines}"

    plan_md = (study_dir / "skill_directives" / "plan.md").read_text(encoding="utf-8")
    review_md = (study_dir / "skill_directives" / "review.md").read_text(encoding="utf-8")
    grill_md = (study_dir / "skill_directives" / "grill.md").read_text(encoding="utf-8")
    exam_md = (study_dir / "skill_directives" / "exam.md").read_text(encoding="utf-8")
    packs_skills = Path(__file__).resolve().parents[2] / "packs" / "ai-engineering" / "skills"
    sysdesign_md = (packs_skills / "sysdesign.md").read_text(encoding="utf-8")
    repo_md = (packs_skills / "repo.md").read_text(encoding="utf-8")

    assert "严禁调用任何写工具" in plan_md and "严禁把仓库观察降格为自述" in plan_md
    assert "覆盖首轮及后续追问中的示范对话/对比录音" in review_md
    assert "决策分界线" in grill_md

    # Artificial total-length clamps must be removed (keep <=130 ONLY on live mode=mock single interviewer turn)
    for clamp in ("≤600", "≤780", "≤350", "≤750", "≤450", "≤650", "≤760", "≤1,050", "≤620"):
        for doc in (plan_md, review_md, grill_md, exam_md, sysdesign_md, repo_md):
            assert clamp not in doc, f"Found retired total-length clamp {clamp}"
    assert "≤130 中文字" in grill_md


def test_ste100_readability_open_length_and_visual_craft_upgrades() -> None:
    # Widened output token budgets to eliminate mid-sentence truncation on thinking models
    assert Settings.model_fields["private_llm_max_output_tokens"].default >= 12000
    assert Settings.model_fields["study_flash_output_tokens"].default >= 16384
    assert Settings.model_fields["study_strong_output_tokens"].default >= 24000
    assert OUTPUT_BUDGET_PRESETS["standard"] >= 12288
    assert OUTPUT_BUDGET_PRESETS["detailed"] >= 24000

    # ASD-STE100 plain language, mandatory term explanation, airy paragraphs, open length
    zh_base = localized_message("teaching.base", "zh-CN")
    en_base = localized_message("teaching.base", "en")
    assert "ASD-STE100" in zh_base
    assert "专业术语" in zh_base and "2–3 句" in zh_base and "放开总体篇幅" in zh_base
    assert "ASD-STE100" in en_base
    assert "2-3 sentences" in en_base

    # Visual craft standards preserved alongside default-0 discipline
    zh_vis = visual_tools_prompt("zh-CN")
    en_vis = visual_tools_prompt("en")
    assert "默认" in zh_vis and "≤10 个中文字" in zh_vis and "图文强呼应" in zh_vis
    assert "Default to 0" in en_vis and "<=4 English words" in en_vis
