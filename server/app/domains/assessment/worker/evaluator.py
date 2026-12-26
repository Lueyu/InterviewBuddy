"""单题规则引擎判分、填空语义等价轨道与冻结开放题 Judge 调度器。"""
from __future__ import annotations

from app.domains.assessment.worker.outbox import log
import sys
import json
from copy import deepcopy
from types import SimpleNamespace


from app.platform.i18n.generation import generation_message, saved_language
from app.ai.eval.rubric_contract import AssessmentJudgeError, Judgement, validate_judgement
from app.domains.assessment.versions import digest
from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope


def _pkg():
    return sys.modules[__package__]

def _format_rule_result(
    payload,
    result,
    *,
    reasoning: str | None = None,
    judge_version: str = 'rule-v2',
    semantic_matches: set[int] | None = None,
    usage: dict | None = None,
):
    language = saved_language(payload.get('generation_language'))
    qtype = payload.get('qtype', 'open')
    rubric = payload.get('rubric') or {}
    maximum = float(rubric.get('max_points', 5))
    criteria = [{
        'criterion_id': c['criterion_id'],
        'title': c['title'],
        'score': 0,
        'max_score': 4,
        'answer_quotes': [],
        'satisfied_anchors': [next(a['anchor_id'] for a in c['score_anchors'] if a['score'] == 0)],
        'missing_points': [c['title']],
        'reasoning_summary': generation_message('grade.blank_criterion', language),
        'why_not_higher': generation_message('grade.blank_improve', language),
    } for c in rubric.get('criteria', [])]

    def names(values):
        return [p.get('title', '') if isinstance(p, dict) else str(p) for p in values]

    default_reason = (
        generation_message('grade.blank_answer', language)
        if qtype in ('open', 'code', 'case_proposal')
        else generation_message('grade.multiple_choice', language)
    )
    formatted = {
        'verdict': result['verdict'],
        'points': float(result['points']),
        'hits': result.get('hits', []),
        'misses': result.get('misses', []),
        'max_points': maximum,
        'overall_score': round(100 * float(result['points']) / maximum, 1) if maximum else 0.0,
        'hit': names(result.get('hits', [])),
        'missing': names(result.get('misses', [])) or [c['title'] for c in criteria],
        'reasoning': reasoning or default_reason,
        'criterion_scores': criteria,
        'question_id': payload['question_id'],
        'answer_revision_id': payload['answer_revision_id'],
        'rubric_version': rubric.get('rubric_version', digest(rubric)),
        'judge_version': judge_version,
        'validation_status': 'VALID',
        'confidence_status': 'DETERMINISTIC_RULE' if judge_version == 'rule-v2' else 'HYBRID_SEMANTIC',
        'calibration_status': rubric.get('calibration_status', 'UNASSESSED'),
        'needs_human_review': False,
        'usage': usage or {'model_calls': 0},
        'request_meta': {'request_started': bool(usage and usage.get('model_calls'))},
    }
    if semantic_matches:
        formatted['semantic_matches'] = sorted(semantic_matches)
    return formatted


def rule_result(payload, *, semantic_matches: set[int] | None = None, semantic_usage: dict | None = None):
    from app.domains.assessment.versions import fill_blank_rubric, mcq_rubric, multi_choice_rubric, spot_bug_rubric
    from app.domains.assessment.grading.scorer import score_fill_blank, score_question

    payload = deepcopy(payload)
    qtype = payload['qtype']
    if qtype in ('mcq', 'single_choice'):
        payload['rubric'] = mcq_rubric(payload.get('rubric'), payload.get('options'))
    elif qtype == 'multi_choice':
        payload['rubric'] = multi_choice_rubric(payload.get('rubric'), payload.get('options'))
    elif qtype == 'fill_blank':
        payload['rubric'] = fill_blank_rubric(payload.get('rubric'), payload.get('title'))
    elif qtype == 'spot_bug':
        payload['rubric'] = spot_bug_rubric(payload.get('rubric'), payload.get('options'))

    q = SimpleNamespace(**payload)
    submitted = payload.get('submitted_answer') or {}
    structured = submitted.get('structured_answer')
    choice = submitted.get('choice_index')
    options = payload.get('options') or []
    if qtype in ('mcq', 'single_choice') and choice is not None and (type(choice) is not int or not 0 <= choice < len(options)):
        raise AssessmentJudgeError('INVALID_INPUT', '冻结选项不属于本题，不能生成有效成绩')
    if qtype == 'multi_choice' and structured is not None:
        indices = structured.get('choice_indices')
        if not isinstance(indices, list) or any(type(i) is not int or not 0 <= i < len(options) for i in indices):
            raise AssessmentJudgeError('INVALID_INPUT', '多选冻结选项不合法，不能生成有效成绩')
    if qtype == 'spot_bug':
        eff_choice = choice if choice is not None else (structured.get('choice_index') if isinstance(structured, dict) else None)
        if eff_choice is not None and (not options or type(eff_choice) is not int or not 0 <= eff_choice < len(options)):
            raise AssessmentJudgeError('INVALID_INPUT', '排错题冻结选项不合法，不能生成有效成绩')
    has_case_sections = (
        qtype == 'case_proposal'
        and isinstance(structured, dict)
        and isinstance(structured.get('sections'), list)
        and any(
            isinstance(sec, dict) and str(sec.get('body') or sec.get('content') or '').strip()
            for sec in structured.get('sections') or []
        )
    )
    if qtype in ('open', 'code', 'case_proposal') and ((submitted.get('text_answer') or '').strip() or has_case_sections):
        raise AssessmentJudgeError('INVALID_INPUT', '非空开放题不得规则降级评分')

    if qtype == 'fill_blank':
        blanks = (structured or {}).get('blanks')
        if blanks is None and isinstance(submitted.get('text_answer'), str) and submitted.get('text_answer').strip():
            blanks = [part.strip() for part in submitted['text_answer'].split('|')]
        spec_count = len((payload.get('rubric') or {}).get('blanks') or [])
        valid_semantic = {
            i for i in (semantic_matches or set())
            if type(i) is int and 0 <= i < spec_count and blanks and i < len(blanks) and str(blanks[i]).strip()
        }
        result = score_fill_blank(q, blanks, semantic_matches=valid_semantic)
        used_semantic = bool(valid_semantic)
        return _format_rule_result(
            payload,
            result,
            judge_version='rule-semantic-v2' if used_semantic else 'rule-v2',
            semantic_matches=valid_semantic if used_semantic else None,
            usage=semantic_usage if used_semantic else None,
        )

    result = score_question(
        q,
        choice_index=choice,
        text=submitted.get('text_answer') if qtype == 'spot_bug' else None,
        structured_answer=structured,
    )
    return _format_rule_result(payload, result)


def _validate_outbox_result(result: dict, claim, *, source_flag: str = 'recovered_from_local_outbox') -> dict:
    payload = claim.payload
    if result.get('judge_version') in ('rule-v2', 'rule-semantic-v2'):
        saved_sem = {i for i in (result.get('semantic_matches') or []) if type(i) is int}
        rebuilt = rule_result(payload, semantic_matches=saved_sem or None, semantic_usage=result.get('usage'))
        return {
            **rebuilt,
            'request_meta': {**(rebuilt.get('request_meta') or {}), source_flag: True, 'request_started': False},
        }
    if isinstance(result.get('raw_response'),str):
        fields=json.loads(result['raw_response'])
    else:
        from app.ai.eval.rubric_contract import CriterionScore, DetectedError
        fields={k:result[k] for k in Judgement.model_fields if k in result}
        fields['criterion_scores']=[{**{k:r[k] for k in CriterionScore.model_fields if k in r},
            'score':r.get('judge_score',r['score'])} for r in result['criterion_scores']]
        fields['critical_errors']=[{k:r[k] for k in DetectedError.model_fields if k in r} for r in result['critical_errors']]
    valid=validate_judgement(fields,rubric=payload['rubric'],text=payload['submitted_answer'].get('text_answer') or '',
        question_id=payload['question_id'],answer_revision_id=payload['answer_revision_id'])
    recovered = {**valid,**{k:result.get(k) for k in ('usage','raw_response')},
        'request_meta':{**(result.get('request_meta') or {}),source_flag:True,'request_started':False}}
    return _validate_project_result(recovered, payload)


def cached_result(path, claim):
    if not path.exists():
        return None
    saved = json.loads(path.read_text(encoding='utf-8'))
    if any(saved.get(k) != getattr(claim, k) for k in ('run_id', 'step_id', 'input_hash', 'generation')):
        raise ValueError('outbox identity mismatch')
    return _validate_outbox_result(saved['result'], claim, source_flag='recovered_from_local_outbox')


def _validate_project_result(result, payload):
    if payload.get('learning_activity_kind') != 'PROJECT': return result
    from app.domains.project.practice import validate_review_result
    try:
        return validate_review_result(result, payload)
    except AssessmentJudgeError as error:
        # Semantic checks happen after the paid, structurally valid response.
        # Preserve actual usage and the private response for the failed attempt.
        error.raw_response = result.get('raw_response')
        error.usage = result.get('usage') or error.usage
        error.request_meta = {**(result.get('request_meta') or {}), **(error.request_meta or {})}
        raise


FILL_BLANK_SEMANTIC_SYSTEM = (
    'You check strict technical equivalence for fill-in-the-blank answers. '
    'Return {"equivalent_indices": [int, ...]} listing only indices where the candidate answer is technically equivalent to accepted_keywords.'
)


async def _semantic_fill_blank_matches(claim, cfg, payload, blanks, unmatched_indices) -> tuple[set[int], dict | None]:
    """Optional semantic equivalence track for non-empty fill_blank slots when LLM is configured."""
    if not unmatched_indices or not all(cfg.get(k) for k in ('provider', 'model', 'base_url', 'api_key')):
        return set(), None
    from pydantic import BaseModel, Field

    class BlankCheck(BaseModel):
        equivalent_indices: list[int] = Field(default_factory=list)

    spec_blanks = (payload.get('rubric') or {}).get('blanks') or []
    items = []
    for idx in unmatched_indices:
        if idx < len(spec_blanks) and idx < len(blanks) and str(blanks[idx]).strip():
            spec = spec_blanks[idx]
            items.append({
                'index': idx,
                'label': spec.get('label', f'blank_{idx}'),
                'accepted_keywords': spec.get('accepted_keywords', []),
                'semantic_hint': spec.get('semantic_hint', ''),
                'candidate_answer': str(blanks[idx]).strip(),
            })
    if not items:
        return set(), None
    try:
        from app.ai.llm.adapter import prompt_messages

        res = await AgentAdapter().complete_structured(
            prompt_messages(
                FILL_BLANK_SEMANTIC_SYSTEM,
                json.dumps({'question': payload.get('title', ''), 'blanks': items}, ensure_ascii=False),
            ),
            BlankCheck,
            cfg=cfg,
            timeout=60,
            billing_scope=BillingScope(claim.workspace_id, f"assessment:{claim.run_id}:step:{claim.step_id}:blank"),
        )
        if res.ok and res.parsed is not None:
            valid_set = set(unmatched_indices)
            matched = {i for i in res.parsed.equivalent_indices if type(i) is int and i in valid_set}
            usage = {**(res.usage or {}), 'model_calls': res.calls or 1}
            return matched, usage
    except Exception:
        log.warning('fill_blank semantic check fell back to deterministic keywords', exc_info=True)
    return set(), None


async def evaluate(claim, cfg, repair=None, *, use_cache: bool = True, sandbox_executor=None, prior_sandbox=None):
    payload = claim.payload
    qtype = payload['qtype']
    submitted = payload.get('submitted_answer') or {}
    if qtype in ('mcq', 'single_choice', 'multi_choice', 'spot_bug'):
        return rule_result(payload)
    if qtype == 'fill_blank':
        from app.domains.assessment.versions import fill_blank_rubric
        from app.domains.assessment.grading.scorer import score_fill_blank

        validated_payload = deepcopy(payload)
        validated_payload['rubric'] = fill_blank_rubric(validated_payload.get('rubric'), validated_payload.get('title'))
        structured = submitted.get('structured_answer') or {}
        blanks = structured.get('blanks')
        if blanks is None and isinstance(submitted.get('text_answer'), str) and submitted.get('text_answer').strip():
            blanks = [part.strip() for part in submitted['text_answer'].split('|')]
        base = score_fill_blank(SimpleNamespace(**validated_payload), blanks)
        semantic, sem_usage = await _pkg()._semantic_fill_blank_matches(
            claim, cfg, validated_payload, blanks or [], base.get('unmatched_indices') or []
        )
        return rule_result(validated_payload, semantic_matches=semantic, semantic_usage=sem_usage)
    if not (submitted.get('text_answer') or '').strip():
        return rule_result(payload)
    if not all(cfg.get(k) for k in ('provider', 'model', 'base_url', 'api_key')):
        raise AssessmentJudgeError('NOT_CONFIGURED', '尚未配置可用评分模型，原答已保存')
    lang = saved_language(payload['generation_language']) if 'generation_language' in payload else None
    qv = payload.get('question_version')
    from app.domains.assessment.grading.cache import lookup_cached_judgement, store_cached_judgement

    sandbox_verification = None
    sandbox_evidence_hash = None
    effective_format = str(payload.get('answer_format') or qtype)
    if effective_format in ('code', 'coding') and (submitted.get('text_answer') or '').strip():
        from app.domains.assessment.grading.sandbox_runner import (
            make_not_executed_sandbox_record,
            verify_claim_code_with_device,
        )

        # Never auto-re-execute code on LLM retry/repair after a prior execution or unconfirmed outcome.
        if isinstance(prior_sandbox, dict) and (
            prior_sandbox.get('executed') is True
            or prior_sandbox.get('reason_code') == 'EXECUTION_UNCONFIRMED'
        ):
            sandbox_verification = deepcopy(prior_sandbox)
        else:
            try:
                sandbox_verification = await verify_claim_code_with_device(
                    payload,
                    workspace_id=claim.workspace_id,
                    code=submitted.get('text_answer') or '',
                    executor=sandbox_executor,
                )
            except Exception as exc:
                log.warning('sandbox verification failed open to rubric grading', exc_info=True)
                sandbox_verification = make_not_executed_sandbox_record(
                    reason_code='SANDBOX_DISPATCH_ERROR',
                    total_count=len(payload.get('test_cases') or ()),
                    detail=type(exc).__name__,
                )
        if isinstance(sandbox_verification, dict) and sandbox_verification.get('executed') is True:
            sandbox_evidence_hash = digest({
                'status': sandbox_verification.get('status'),
                'ok': sandbox_verification.get('ok'),
                'passed_count': sandbox_verification.get('passed_count'),
                'total_count': sandbox_verification.get('total_count'),
                'exit_code': sandbox_verification.get('exit_code'),
                'test_results': sandbox_verification.get('test_results') or [],
                'stderr_excerpt': sandbox_verification.get('stderr_excerpt') or '',
            })

    if use_cache and not repair:
        cached = await lookup_cached_judgement(
            workspace_id=claim.workspace_id,
            question_id=payload['question_id'],
            answer_revision_id=payload['answer_revision_id'],
            title=payload['title'],
            qtype=qtype,
            rubric=payload['rubric'],
            text=submitted.get('text_answer') or '',
            cfg=cfg,
            language=lang,
            question_version=qv,
            sandbox_evidence_hash=sandbox_evidence_hash,
        )
        if cached is not None:
            try:
                validated_cached = _validate_project_result(cached, payload)
                if sandbox_verification is not None:
                    validated_cached = {
                        **validated_cached,
                        'request_meta': {
                            **(validated_cached.get('request_meta') or {}),
                            'sandbox_verification': sandbox_verification,
                        },
                    }
                return validated_cached
            except AssessmentJudgeError:
                pass
    judge_extra = (
        {'sandbox_verification': sandbox_verification}
        if isinstance(sandbox_verification, dict) and sandbox_verification.get('executed') is True
        else {}
    )
    try:
        result = await _pkg().judge_frozen_answer(
            AgentAdapter(),
            question_id=payload['question_id'],
            answer_revision_id=payload['answer_revision_id'],
            title=payload['title'],
            skill_name=payload.get('skill_name'),
            rubric=payload['rubric'],
            text=submitted.get('text_answer'),
            llm_config=cfg,
            timeout=180,
            repair_diagnostic=repair,
            billing_scope=BillingScope(claim.workspace_id, f"assessment:{claim.run_id}:step:{claim.step_id}"),
            language=lang,
            **judge_extra,
        )
    except AssessmentJudgeError as exc:
        if sandbox_verification is not None:
            exc.request_meta = {**(exc.request_meta or {}), 'sandbox_verification': sandbox_verification}
        raise
    validated = _validate_project_result(result, payload)
    if sandbox_verification is not None:
        validated = {
            **validated,
            'request_meta': {
                **(validated.get('request_meta') or {}),
                'sandbox_verification': sandbox_verification,
            },
        }
    if not repair:
        await store_cached_judgement(
            workspace_id=claim.workspace_id,
            question_id=payload['question_id'],
            title=payload['title'],
            qtype=qtype,
            rubric=payload['rubric'],
            text=submitted.get('text_answer') or '',
            cfg=cfg,
            result=validated,
            language=lang,
            question_version=qv,
            sandbox_evidence_hash=sandbox_evidence_hash,
        )
    return validated

