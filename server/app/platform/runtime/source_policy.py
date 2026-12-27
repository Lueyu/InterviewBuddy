"""Disclosure policy for Edge RPCs, including host-free exam snippets."""
from collections.abc import Mapping
from typing import Any

from app.platform.runtime.profile import get_profile_defaults

SOURCE_RPC_METHODS = frozenset({'list_tree', 'read_slices', 'read_symbol_slice', 'read_skeletons', 'search_text', 'fast_search', 'run_readonly_command', 'git_forensics'})
SNIPPET_FIELDS = frozenset({'task_kind', 'kind', 'mode', 'purpose', 'language', 'code', 'test_cases', 'timeout_seconds', 'stdin', 'files', 'read_only_files'})

def explicit_snippet_only(params: Mapping[str, Any]) -> bool:
    kinds = [params[k] for k in ('task_kind', 'kind', 'mode') if k in params]
    if not kinds or any(not isinstance(k, str) or k not in {'sandbox.verify_code', 'verify_code', 'snippet_verify'} for k in kinds):
        return False
    if {k for k, v in params.items() if v is not None} - SNIPPET_FIELDS or not isinstance(params.get('code'), str) or not params['code'].strip():
        return False
    if params.get('language', 'python') != 'python' or params.get('purpose', 'snippet_verify') != 'snippet_verify':
        return False
    for key in ('files', 'read_only_files'):
        files = params.get(key)
        if files is not None and (not isinstance(files, Mapping) or any(not isinstance(p, str) or not isinstance(v, str) or p.startswith(('/', '\\')) or ':' in p or '..' in p.replace('\\', '/').split('/') for p, v in files.items())):
            return False
    return True

def can_dispatch_source_rpc(
    method: str,
    params: Mapping[str, Any],
    *,
    allow_cloud_opt_in: bool | None = None,
) -> bool:
    if allow_cloud_opt_in is False:
        if method in SOURCE_RPC_METHODS:
            return False
        return method != 'sandbox_run' or explicit_snippet_only(params)
    if get_profile_defaults().can_transfer_source:
        return True
    if allow_cloud_opt_in and method in SOURCE_RPC_METHODS:
        return True
    if method in SOURCE_RPC_METHODS:
        return False
    return method != 'sandbox_run' or explicit_snippet_only(params)

def requires_source_grant(method: str, params: Mapping[str, Any]) -> bool:
    return method in SOURCE_RPC_METHODS or (method == 'sandbox_run' and not explicit_snippet_only(params))


def can_run_device_task(kind: str, params: Mapping[str, Any]) -> bool:
    """Mailbox is not a second cloud source channel; live cloud source reads use Edge WSS exclusively."""
    if get_profile_defaults().can_accept_code_archives:
        return True
    return kind == 'sandbox.verify_code' and explicit_snippet_only({'task_kind': kind, **params})
