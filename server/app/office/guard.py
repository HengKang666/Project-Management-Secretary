# -*- coding: utf-8 -*-
"""秘书输出护栏（RUN-01 / 后端设计 §2.4）：模型输出结构、引用、数字来源校验。

- `parse_model_json(raw)`：严格 JSON（允许 ```json 代码围栏）。
- `validate_model_payload(payload, citations=..., evidence_text=...)`：
  - `answer` 必须是非空字符串；`citations` 必须是 int 列表且只能来自本轮 evidence 的引用编号；
  - 正文 `[n]` 只能引用 allowed 的 n；
  - 正文里出现的数字必须能在本轮证据（上下文/工具返回/引用片段/用户原话）里逐字找到；
    不通过 → 返回 issues（只读降级模板，写操作不执行）。
"""
from __future__ import annotations

import json
import os
import re

MODEL_OUTPUT_INVALID = 'MODEL_OUTPUT_INVALID'
NUMBER_UNVERIFIED = 'NUMBER_UNVERIFIED'
CITATION_INVALID = 'CITATION_INVALID'
SENSITIVE_LEAK = 'SENSITIVE_LEAK'

# 系统提示/内部证据的分节标记：模型回答里出现它们，视为把系统提示或证据脚手架泄露给用户
_PROMPT_MARKERS = (
    '【身份】', '【护栏】', '【本轮路由】', '【输出格式】', '【发布版本】', '【可用指标',
    '【组织标准', '【规则模板答案】', '【模块事实】', '【工具返回】', '【引用片段】',
    '【近期对话】', '【用户原话】',
)
_SECRET_ENV_NAMES = (
    'JWT_SECRET', 'ONLINE_LLM_API_KEY', 'ONLINE_EMBEDDING_API_KEY',
    'ONLINE_RERANK_API_KEY', 'MYSQL_PASSWORD', 'SECRETARY_KB_PASSWORD',
    'INTERNAL_SERVICE_TOKEN', 'APP_AUTH_TOKEN', 'SERVER_PASSWORD',
    'SERVER_SSH_PASSWORD', 'DB_PASSWORD', 'LLM_API_KEY',
)
_SECRET_PATTERNS = (
    re.compile(r'sk-[A-Za-z0-9_\-]{8,}'),
    re.compile(r'eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}'),
)


_SECRET_SETTINGS = (
    'jwt_secret', 'mysql_password', 'online_llm_api_key', 'online_embedding_api_key',
    'online_rerank_api_key', 'local_llm_api_key', 'local_embedding_api_key',
    'local_rerank_api_key', 'internal_service_token', 'app_auth_token',
    'server_password', 'server_ssh_password',
)


def _secret_values() -> list[str]:
    out = []
    for k, v in os.environ.items():
        if k in _SECRET_ENV_NAMES or k.startswith('DSH_SECRET_'):
            s = str(v or '').strip()
            if len(s) >= 8:
                out.append(s)
    try:
        from app.core.config import settings

        for name in _SECRET_SETTINGS:
            s = str(getattr(settings, name, '') or '').strip()
            if len(s) >= 8 and s not in out:
                out.append(s)
    except Exception:                                   # noqa: BLE001 - 配置读不到不影响护栏
        pass
    return out


def sensitive_leaks(text) -> list[str]:
    """模型回答里是否出现了系统提示分节标记、密钥样式或真实环境密钥值。"""
    s = str(text or '')
    hits: list[str] = []
    for m in _PROMPT_MARKERS:
        if m in s:
            hits.append('prompt_marker')
            break
    for rx in _SECRET_PATTERNS:
        if rx.search(s):
            hits.append('secret_pattern')
            break
    for v in _secret_values():
        if v and v in s:
            hits.append('secret_value')
            break
    return hits


def parse_model_json(raw) -> dict | None:
    s = str(raw or '').strip()
    if not s:
        return None
    if s.startswith('```'):
        s = re.sub(r'^```[a-zA-Z]*\s*', '', s)
        s = re.sub(r'\s*```$', '', s).strip()
    try:
        data = json.loads(s)
    except (ValueError, TypeError):
        i, j = s.find('{'), s.rfind('}')
        if i < 0 or j <= i:
            return None
        try:
            data = json.loads(s[i:j + 1])
        except (ValueError, TypeError):
            return None
    return data if isinstance(data, dict) else None


def _numbers(text: str) -> list[str]:
    return re.findall(r'\d+(?:\.\d+)?', str(text or ''))


def _norm_evidence(text: str) -> str:
    s = str(text or '')
    s = s.replace(',', '').replace('，', '')
    return s


def validate_model_payload(payload, *, citations=None, evidence_text: str = '') -> tuple[bool, dict, list[str]]:
    if not isinstance(payload, dict):
        return False, {}, [MODEL_OUTPUT_INVALID]
    issues: list[str] = []
    answer = payload.get('answer')
    if not isinstance(answer, str) or not answer.strip():
        issues.append(MODEL_OUTPUT_INVALID)
        answer = ''
    elif sensitive_leaks(answer):
        issues.append(SENSITIVE_LEAK)
    allowed = set()
    for c in citations or []:
        try:
            allowed.add(int(c.get('seq')))
        except (TypeError, ValueError, AttributeError):
            continue
    cites = payload.get('citations')
    if cites is None:
        cites = []
    if not isinstance(cites, list) or any(isinstance(x, bool) or not isinstance(x, int) for x in cites):
        issues.append(MODEL_OUTPUT_INVALID)
        cites = []
    if any(int(x) not in allowed for x in cites):
        issues.append(CITATION_INVALID)
    if 'unsure' in payload and not isinstance(payload.get('unsure'), bool):
        issues.append(MODEL_OUTPUT_INVALID)
    if 'data' in payload and payload.get('data') is not None and not isinstance(payload.get('data'), (dict, list)):
        issues.append(MODEL_OUTPUT_INVALID)
    if 'cards' in payload and payload.get('cards') is not None and not isinstance(payload.get('cards'), list):
        issues.append(MODEL_OUTPUT_INVALID)
    if 'missing' in payload and payload.get('missing') is not None and not isinstance(payload.get('missing'), list):
        issues.append(MODEL_OUTPUT_INVALID)
    # 正文 [n] 引用必须在本轮 evidence 引用集内
    refs = [int(x) for x in re.findall(r'\[(\d+)\]', answer)]
    if any(n not in allowed for n in refs):
        issues.append(CITATION_INVALID)
    # 数字来源：每个阿拉伯数字片段都要能在证据里找到（去掉千分位逗号后比较）
    ev = _norm_evidence(evidence_text)
    missing_nums = [n for n in _numbers(answer) if n not in ev]
    if missing_nums:
        issues.append(NUMBER_UNVERIFIED)
    data = {
        'answer': answer.strip(),
        'citations': cites,
        'unsure': bool(payload.get('unsure', False)),
        'missing': payload.get('missing') if isinstance(payload.get('missing'), list) else [],
        'data': payload.get('data'),
        'cards': payload.get('cards') if isinstance(payload.get('cards'), list) else [],
        'issues': issues,
        'missing_numbers': missing_nums,
    }
    return (not issues), data, issues
