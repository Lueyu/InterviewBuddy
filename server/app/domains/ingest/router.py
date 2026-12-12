"""One-paste link ingest router: classifies URLs into code, static webpage, or login-wall routes (Spec §19.1)."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import ipaddress
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from app.platform.security.outbound import (
    ModelEndpoint,
    ModelOutboundPolicy,
    OutboundPolicyError,
    parse_endpoint,
)

LinkType = Literal["code_repo", "code_profile", "code_file", "code_pr_commit", "code_archive", "static_webpage", "login_wall_or_js"]
ExecutionLocation = Literal["device", "cloud", "browser_extension_or_screenshot"]
FallbackLocation = Literal["shallow_cloud_card_plus_queue", "queue_only", "browser_extension", "screenshot_upload", "none"]
TargetResourceKind = Literal["project", "jd", "profile_experience"]

_LW_FALLBACK = ["browser_extension", "screenshot_upload", "paste_text", "upload_resume"]
_CODE_FALLBACK = ["device_import", "paste_text"]

PLATFORM_META: dict[str, dict[str, Any]] = {
    "github": {"label_zh": "GitHub", "category": "code_repo", "guidance_zh": "GitHub 仓库由本地设备安全浅克隆分析；设备离线时可先生成云端 API 浅卡并排队。", "fallback_actions": _CODE_FALLBACK},
    "gitcode": {"label_zh": "GitCode", "category": "code_repo", "guidance_zh": "GitCode 仓库由本地设备安全拉取；离线时先生成 API 浅卡或上传代码 ZIP 包。", "fallback_actions": _CODE_FALLBACK},
    "gitee": {"label_zh": "Gitee 码云", "category": "code_repo", "guidance_zh": "Gitee 仓库由本地设备安全拉取；离线时先生成 API 浅卡或上传代码 ZIP 包。", "fallback_actions": _CODE_FALLBACK},
    "gitlab": {"label_zh": "GitLab", "category": "code_repo", "guidance_zh": "GitLab 仓库由本地设备安全拉取；私有实例请先在本地确认信任主机或上传 ZIP 包。", "fallback_actions": _CODE_FALLBACK},
    "bitbucket": {"label_zh": "Bitbucket", "category": "code_repo", "guidance_zh": "Bitbucket 仓库由本地设备安全拉取；离线时先生成 API 浅卡或上传 ZIP 包。", "fallback_actions": _CODE_FALLBACK},
    "codeberg": {"label_zh": "Codeberg", "category": "code_repo", "guidance_zh": "Codeberg 仓库由本地设备安全拉取（设备离线时排队等待设备上线）。", "fallback_actions": ["device_import", "upload_zip"]},
    "azure_devops": {"label_zh": "Azure DevOps", "category": "code_repo", "guidance_zh": "Azure DevOps 仓库由本地设备安全拉取（设备离线时排队等待设备上线）。", "fallback_actions": ["device_import", "upload_zip"]},
    "sourcehut": {"label_zh": "SourceHut", "category": "code_repo", "guidance_zh": "SourceHut 仓库由本地设备安全拉取（设备离线时排队等待设备上线）。", "fallback_actions": ["device_import", "upload_zip"]},
    "git": {"label_zh": "Git 仓库", "category": "code_repo", "guidance_zh": "自建或通用 Git 仓库由本地设备通过 source.import_url 安全拉取。", "fallback_actions": ["device_import", "upload_zip"]},
    "linkedin": {"label_zh": "LinkedIn", "category": "recruitment", "guidance_zh": "LinkedIn 受登录墙保护，不进行远程抓取。请使用浏览器插件在已登录页一键抓取，或上传手机截图 / 导出 PDF 简历 / 直接粘贴经历文本。", "fallback_actions": _LW_FALLBACK},
    "zhipin": {"label_zh": "Boss直聘", "category": "recruitment", "guidance_zh": "Boss直聘页面受登录态与安全验证保护，不进行远程抓取。请使用浏览器插件一键抓取，或上传手机截图 / 导出 PDF 简历 / 粘贴经历文本。", "fallback_actions": _LW_FALLBACK},
    "liepin": {"label_zh": "猎聘", "category": "recruitment", "guidance_zh": "猎聘页面需要本人登录态，不进行远程抓取。请使用浏览器插件抓取当前页面，或上传截图 / PDF 简历 / 粘贴文本。", "fallback_actions": _LW_FALLBACK},
    "maimai": {"label_zh": "脉脉", "category": "recruitment", "guidance_zh": "脉脉个人档案受登录态限制，不进行远程抓取。请使用浏览器插件抓取当前页面，或上传手机截图 / 粘贴文本。", "fallback_actions": _LW_FALLBACK},
    "lagou": {"label_zh": "拉勾", "category": "recruitment", "guidance_zh": "拉勾页面受登录墙限制，不进行远程抓取。请使用浏览器插件抓取当前页面，或上传截图 / PDF / 粘贴文本。", "fallback_actions": _LW_FALLBACK},
    "zhaopin": {"label_zh": "智联招聘", "category": "recruitment", "guidance_zh": "智联招聘页面需登录后访问，不进行远程抓取。请使用浏览器插件抓取当前页面，或上传截图 / Word/PDF / 粘贴文本。", "fallback_actions": _LW_FALLBACK},
    "51job": {"label_zh": "前程无忧", "category": "recruitment", "guidance_zh": "前程无忧（51job）页面受登录与风控限制，不进行远程抓取。请使用浏览器插件抓取，或上传截图 / PDF / 粘贴文本。", "fallback_actions": _LW_FALLBACK},
    "nowcoder": {"label_zh": "牛客", "category": "recruitment", "guidance_zh": "若该牛客页面需要登录才能查看完整内容，请使用浏览器插件抓取或上传截图 / 粘贴正文。", "fallback_actions": _LW_FALLBACK},
    "juejin": {"label_zh": "掘金", "category": "showcase", "guidance_zh": "若文章抓取不完整，可使用浏览器插件或直接复制正文粘贴导入。", "fallback_actions": ["browser_extension", "paste_text"]},
    "csdn": {"label_zh": "CSDN", "category": "showcase", "guidance_zh": "若博客受登录拦截，可使用浏览器插件或复制正文粘贴导入。", "fallback_actions": ["browser_extension", "paste_text"]},
    "zhihu": {"label_zh": "知乎", "category": "showcase", "guidance_zh": "知乎部分专栏需登录查看，可使用浏览器插件或复制正文粘贴导入。", "fallback_actions": ["browser_extension", "paste_text"]},
    "yuque": {"label_zh": "语雀", "category": "showcase", "guidance_zh": "若语雀文档非公开，可使用浏览器插件或导出 Markdown/PDF 上传。", "fallback_actions": ["browser_extension", "paste_text", "upload_resume"]},
    "notion": {"label_zh": "Notion", "category": "showcase", "guidance_zh": "Notion 为动态渲染或私有工作区页面，请使用浏览器插件抓取当前页面，或上传手机截图 / 导出 Markdown。", "fallback_actions": _LW_FALLBACK},
    "feishu": {"label_zh": "飞书文档", "category": "showcase", "guidance_zh": "飞书文档需要本人登录态及动态渲染，请使用浏览器插件抓取当前页面，或上传截图 / 导出 PDF/Markdown。", "fallback_actions": _LW_FALLBACK},
    "portfolio": {"label_zh": "作品集 / 网页", "category": "showcase", "guidance_zh": "若站点为纯前端渲染或无法直连，请使用浏览器插件或直接粘贴正文。", "fallback_actions": ["browser_extension", "paste_text", "upload_resume"]},
    "resume": {"label_zh": "简历文档", "category": "recruitment", "guidance_zh": "支持 PDF/DOCX/HTML/Markdown/JSON Resume 零落盘解析。", "fallback_actions": ["upload_resume", "paste_text"]},
    "pasted_text": {"label_zh": "文本导入", "category": "recruitment", "guidance_zh": "支持直接粘贴项目或简历经历并自动拆分多个项目。", "fallback_actions": ["paste_text"]},
}

_HOST_PROVIDER_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("github.com",), "github"),
    (("gitcode.com",), "gitcode"),
    (("gitee.com",), "gitee"),
    (("gitlab.com",), "gitlab"),
    (("bitbucket.org",), "bitbucket"),
    (("codeberg.org",), "codeberg"),
    (("dev.azure.com",), "azure_devops"),
    (("git.sr.ht",), "sourcehut"),
    (("linkedin.com", "lnkd.in"), "linkedin"),
    (("zhipin.com",), "zhipin"),
    (("liepin.com",), "liepin"),
    (("maimai.cn",), "maimai"),
    (("lagou.com",), "lagou"),
    (("zhaopin.com",), "zhaopin"),
    (("51job.com",), "51job"),
    (("nowcoder.com",), "nowcoder"),
    (("juejin.cn",), "juejin"),
    (("csdn.net",), "csdn"),
    (("zhihu.com",), "zhihu"),
    (("yuque.com",), "yuque"),
    (("notion.so", "notion.site"), "notion"),
    (("feishu.cn", "larkoffice.com"), "feishu"),
)

_CODE_PROVIDERS = frozenset({"github", "gitcode", "gitee", "gitlab", "bitbucket", "codeberg", "azure_devops", "sourcehut", "git"})
_CLOUD_REACHABLE_CODE_PROVIDERS = frozenset({"github", "gitee", "gitcode", "gitlab", "bitbucket"})
LOGIN_WALL_PROVIDERS = frozenset({"linkedin", "zhipin", "liepin", "maimai", "lagou", "zhaopin", "51job", "notion", "feishu"})
_RESERVED_SINGLE_SEGS = frozenset({"explore", "search", "login", "signup", "topics", "settings", "orgs", "features", "pricing", "marketplace"})
_SCP_SSH_RE = re.compile(r"^([A-Za-z0-9_.-]+)@([A-Za-z0-9.-]+):([^\s]+)$")
_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")
_ALIBABA_META_IP = ipaddress.IPv4Address("100.100.100.200")
_META_HOSTS = frozenset({"metadata.google.internal"})


@dataclass(frozen=True)
class IngestRouteDecision:
    url: str
    origin_url: str
    endpoint: ModelEndpoint | None
    scheme: str
    host: str
    port: int | None
    link_type: LinkType
    category: str
    legacy_category: str
    provider: str
    platform_label: str
    execution_location: ExecutionLocation
    fallback_location: FallbackLocation
    cloud_reachable: bool
    owner: str = ""
    repo: str = ""
    branch: str = ""
    focus_path: str = ""
    focus_ref: str = ""
    archive_format: str = ""
    target_resource_kind: TargetResourceKind = "project"
    profile_repo_limit: int = 3
    is_ssh: bool = False
    guidance_zh: str = ""
    fallback_actions: tuple[str, ...] = ()

    def to_legacy_parsed_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "origin_url": self.origin_url,
            "endpoint": self.endpoint,
            "host": self.host,
            "provider": self.provider,
            "platform_label": self.platform_label,
            "category": self.legacy_category,
            "link_type": self.link_type,
            "owner": self.owner,
            "repo": self.repo,
            "branch": self.branch,
            "focus_path": self.focus_path,
            "focus_ref": self.focus_ref,
            "archive_format": self.archive_format,
        }

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("endpoint", None)
        data["fallback_actions"] = list(self.fallback_actions)
        return data


def _host_matches(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith("." + suffix)


def normalize_ingest_url(raw: str) -> str:
    val = (raw or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", val):
        left, right = val.split("/", 1)
        if left not in (".", "..") and right not in (".", ".."):
            return f"https://github.com/{val}"
    return val


def _detect_archive_format(path: str) -> str:
    low = (path or "").lower()
    for ext in (".tar.gz", ".tgz", ".zip"):
        if low.endswith(ext):
            return ext.lstrip(".")
    return ""


def _infer_target_resource_kind(link_type: LinkType, provider: str, path: str) -> TargetResourceKind:
    low = (path or "").lower()
    if any(tok in low for tok in ("/jobs/", "/job/", "/job_detail", "/jd/", "/jd.", "/positions/")) or provider in ("lagou", "zhaopin", "51job"):
        return "jd"
    if link_type == "login_wall_or_js" and (
        provider in ("linkedin", "zhipin", "liepin", "maimai") or any(tok in low for tok in ("/in/", "/resume", "/profile", "/card"))
    ):
        return "profile_experience"
    return "project"


def _check_metadata_or_private_literal(host: str, *, allow_private: bool) -> None:
    if host in _META_HOSTS:
        raise ValueError("Metadata hostnames are blocked")
    if (host in ("localhost", "localhost.localdomain") or host.endswith((".local", ".internal", ".localhost", ".localdomain"))) and not allow_private:
        raise ValueError("Local or internal hostnames are not allowed on cloud route")
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        return
    check_ip = getattr(ip_obj, "ipv4_mapped", None) or ip_obj
    if check_ip.is_link_local or check_ip.is_multicast or check_ip.is_unspecified or (isinstance(check_ip, ipaddress.IPv4Address) and check_ip == _ALIBABA_META_IP):
        raise ValueError("Metadata, link-local, or unspecified IP addresses are blocked")
    in_cgnat = isinstance(check_ip, ipaddress.IPv4Address) and check_ip in _CGNAT_NET
    if not allow_private and (in_cgnat or check_ip.is_private or check_ip.is_loopback or check_ip.is_reserved or not check_ip.is_global):
        raise ValueError("Private, loopback, or CGNAT IP addresses are blocked on cloud route")


def _classify_code_path(provider: str, segs: list[str], archive_fmt: str) -> tuple[LinkType, str, str, str, str, str]:
    owner = repo = branch = focus_path = focus_ref = ""
    if provider == "gitlab":
        clean_segs = list(segs)
        tail: list[str] = []
        if "-" in clean_segs:
            dash_idx = clean_segs.index("-")
            tail = clean_segs[dash_idx + 1 :]
            clean_segs = clean_segs[:dash_idx]
        if len(clean_segs) >= 2:
            repo = clean_segs[-1].removesuffix(".git")
            owner = "/".join(clean_segs[:-1])
        elif len(clean_segs) == 1 and clean_segs[0].lower() not in _RESERVED_SINGLE_SEGS:
            owner = clean_segs[0]
            return ("code_archive" if archive_fmt else "code_profile"), owner, "", "", "", ""
        if archive_fmt:
            return "code_archive", owner, repo, "", "", ""
        if len(tail) >= 2 and tail[0] in ("merge_requests", "commit"):
            return "code_pr_commit", owner, repo, "", "", f"{tail[0]}/{tail[1]}"
        if len(tail) >= 2 and tail[0] in ("tree", "blob"):
            branch = tail[1]
            if len(tail) >= 3:
                focus_path = "/".join(tail[2:])
                return "code_file", owner, repo, branch, focus_path, ""
        return "code_repo", owner, repo, branch, "", ""

    if len(segs) >= 2 and segs[0].lower() not in _RESERVED_SINGLE_SEGS:
        owner, repo = segs[0], segs[1].removesuffix(".git")
        if archive_fmt:
            return "code_archive", owner, repo, "", "", ""
        if len(segs) >= 4 and segs[2] in ("pull", "pulls", "pull-requests", "merge_requests", "commit", "commits"):
            kind_norm = "pull" if segs[2] in ("pull", "pulls") else ("commit" if segs[2] in ("commit", "commits") else segs[2])
            return "code_pr_commit", owner, repo, "", "", f"{kind_norm}/{segs[3]}"
        if len(segs) >= 4 and segs[2] in ("tree", "blob", "src"):
            branch = segs[3]
            if len(segs) >= 5:
                return "code_file", owner, repo, branch, "/".join(segs[4:]), ""
            return "code_repo", owner, repo, branch, "", ""
        return "code_repo", owner, repo, "", "", ""

    if len(segs) == 1 and segs[0].lower() not in _RESERVED_SINGLE_SEGS:
        return ("code_archive" if archive_fmt else "code_profile"), segs[0], "", "", "", ""
    return ("code_archive" if archive_fmt else "code_repo"), "", "", "", "", ""


def _build_code_decision(
    *,
    url: str,
    origin_url: str,
    endpoint: ModelEndpoint | None,
    scheme: str,
    host: str,
    port: int | None,
    provider: str,
    segs: list[str],
    archive_fmt: str,
    is_ssh: bool,
) -> IngestRouteDecision:
    if archive_fmt:
        if provider in _CODE_PROVIDERS:
            _, owner, repo, branch, focus_path, focus_ref = _classify_code_path(provider, segs, archive_fmt)
        else:
            owner = repo = branch = focus_path = focus_ref = ""
        link_type: LinkType = "code_archive"
    else:
        link_type, owner, repo, branch, focus_path, focus_ref = _classify_code_path(provider, segs, "")
    meta = PLATFORM_META.get(provider, PLATFORM_META["git"])
    cloud_ok = False  # Metadata and source require an online, locally authorized device.
    return IngestRouteDecision(
        url=url,
        origin_url=origin_url,
        endpoint=endpoint,
        scheme=scheme,
        host=host,
        port=port,
        link_type=link_type,
        category=link_type,
        legacy_category="code_profile" if link_type == "code_profile" else "code_repo",
        provider=provider,
        platform_label=meta["label_zh"],
        execution_location="device",
        fallback_location="none",
        cloud_reachable=cloud_ok,
        owner=owner,
        repo=repo,
        branch=branch,
        focus_path=focus_path,
        focus_ref=focus_ref,
        archive_format=archive_fmt,
        target_resource_kind="project",
        profile_repo_limit=3,
        is_ssh=is_ssh,
        guidance_zh="请连接在线本地设备，并在本机确认仓库及脱敏证据卡传输范围后重试；云端不抓取仓库。",
        fallback_actions=("device_import", "paste_text"),
    )


def classify_ingest_url(url: str) -> IngestRouteDecision:
    """Validate and classify any pasted URL into code, static webpage, or login-wall route."""
    raw = normalize_ingest_url(url)
    if not raw or len(raw) > 2048 or any(ord(c) <= 32 or ord(c) == 127 for c in raw) or "%00" in raw.lower() or "\\" in raw or raw.startswith("-"):
        raise ValueError("Invalid ingest URL")
    low = raw.lower()
    if low.startswith(("ext:", "file:", "javascript:", "data:", "vbscript:", "ftp:", "git:")) or "::" in low.split("/", 1)[0]:
        raise ValueError("Blocked or unsupported URL scheme")

    scp_match = _SCP_SSH_RE.match(raw) if "://" not in raw else None
    if scp_match:
        user, host, path_part = scp_match.group(1), scp_match.group(2).lower(), scp_match.group(3)
        if ":" in user or user != "git" or ".." in path_part.split("/") or path_part.startswith("-"):
            raise ValueError("Invalid or credential-bearing SSH URL")
        _check_metadata_or_private_literal(host, allow_private=True)
        provider = next((k for sufs, k in _HOST_PROVIDER_RULES if any(_host_matches(host, s) for s in sufs)), "git")
        return _build_code_decision(
            url=raw, origin_url=f"ssh://{host}", endpoint=None, scheme="ssh", host=host, port=22,
            provider=provider if provider in _CODE_PROVIDERS else "git",
            segs=[s for s in path_part.strip("/").split("/") if s], archive_fmt="", is_ssh=True,
        )

    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https", "ssh") or not parts.hostname or "%" in parts.netloc:
        raise ValueError("Only https://, http://, or ssh:// URLs are allowed")
    if scheme in ("http", "https") and (parts.username is not None or parts.password is not None or "@" in parts.netloc):
        raise ValueError("Embedded credentials in URL are not allowed")
    if scheme == "ssh" and (parts.password is not None or (parts.username and (":" in parts.username or parts.username != "git"))):
        raise ValueError("Embedded credentials in SSH URL are not allowed")

    host, port = parts.hostname.lower(), parts.port
    origin_url = f"{scheme}://{host}" + (f":{port}" if port else "")
    endpoint: ModelEndpoint | None = None
    if scheme in ("http", "https"):
        try:
            endpoint = parse_endpoint(origin_url)
        except OutboundPolicyError as exc:
            raise ValueError("Unsafe or malformed URL host") from exc

    provider = next((key for sufs, key in _HOST_PROVIDER_RULES if any(_host_matches(host, s) for s in sufs)), "portfolio")
    archive_fmt = _detect_archive_format(parts.path)
    is_generic_git = scheme == "ssh" or parts.path.lower().endswith(".git") or host.startswith(("git.", "gitlab.", "gitea.", "code.", "gitbucket.")) or "/-/" in parts.path
    if provider == "portfolio" and is_generic_git:
        provider = "gitlab" if (host.startswith("gitlab.") or "/-/" in parts.path) else "git"

    segs = [s for s in parts.path.strip("/").split("/") if s]
    if archive_fmt or provider in _CODE_PROVIDERS:
        _check_metadata_or_private_literal(host, allow_private=True)
        return _build_code_decision(
            url=raw, origin_url=origin_url, endpoint=endpoint, scheme=scheme, host=host, port=port,
            provider=provider, segs=segs, archive_fmt=archive_fmt, is_ssh=(scheme == "ssh"),
        )

    is_nowcoder_profile = provider == "nowcoder" and any(s in ("users", "profile", "resume") for s in segs[:2])
    is_login_wall = provider in LOGIN_WALL_PROVIDERS or is_nowcoder_profile
    _check_metadata_or_private_literal(host, allow_private=False)
    if endpoint is not None:
        try:
            ModelOutboundPolicy(frozenset()).check_address(endpoint.origin, ipaddress.ip_address(host))
        except ValueError:
            pass
        except OutboundPolicyError as exc:
            raise ValueError("Private, loopback, or metadata IP addresses are blocked on cloud route") from exc

    meta = PLATFORM_META.get(provider, PLATFORM_META["portfolio"])
    owner = segs[1] if (provider == "linkedin" and len(segs) >= 2 and segs[0] == "in") else (segs[0] if (provider == "linkedin" and segs) else "")
    link_type: LinkType = "login_wall_or_js" if is_login_wall else "static_webpage"
    return IngestRouteDecision(
        url=raw, origin_url=origin_url, endpoint=endpoint, scheme=scheme, host=host, port=port,
        link_type=link_type, category=link_type, legacy_category=str(meta["category"]),
        provider=provider, platform_label=meta["label_zh"],
        execution_location="browser_extension_or_screenshot" if is_login_wall else "cloud",
        fallback_location="screenshot_upload" if is_login_wall else "browser_extension",
        cloud_reachable=not is_login_wall, owner=owner,
        target_resource_kind=_infer_target_resource_kind(link_type, provider, parts.path),
        guidance_zh=meta["guidance_zh"], fallback_actions=tuple(meta["fallback_actions"]),
    )


__all__ = [
    "ExecutionLocation", "FallbackLocation", "IngestRouteDecision", "LOGIN_WALL_PROVIDERS",
    "LinkType", "PLATFORM_META", "TargetResourceKind", "classify_ingest_url", "normalize_ingest_url",
]
