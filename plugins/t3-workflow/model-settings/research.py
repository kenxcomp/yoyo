"""User-controlled web research consent, post-refresh notifications and benchmark references."""
from datetime import datetime, timezone
import re
from urllib.parse import urlsplit

from settings import SettingsError

CONSENTS = ("unasked", "granted", "denied")
MAX_REFS = 20
MAX_EXCLUDED = 20
HOST_RE = re.compile(r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}")
FRAG_RE = re.compile(r"[a-zA-Z0-9_.:/-]*")
STAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
BLOCKED_TLDS = (".local", ".internal", ".localhost", ".invalid")


def _now_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_text(value, zh_name, en_name, *, max_len=120, allow_empty=False):
    if value is None and allow_empty:
        return ""
    if not isinstance(value, str):
        raise SettingsError(f"{zh_name}格式无效。", f"Invalid {en_name}.")
    text = value.strip()
    if not text:
        if allow_empty:
            return ""
        raise SettingsError(f"请填写{zh_name}。", f"{en_name} is required.")
    if len(text) > max_len or not text.isprintable() or any(ord(c) < 32 for c in text):
        raise SettingsError(f"{zh_name}长度须在 1 至 {max_len} 个可打印字符内。",
                            f"{en_name} must be 1 to {max_len} printable characters.")
    return text


def validate_url(value):
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise SettingsError("参考链接格式无效。", "Invalid reference URL.")
    url = value.strip()
    if not url:
        return ""
    if len(url) > 1024 or not url.isascii() or not url.isprintable() or any(c in url for c in " \t\r\n\\?@<>"):
        raise SettingsError("参考链接须为公开的 HTTPS 地址（不含查询参数或凭据）。",
                            "Reference URL must be a public HTTPS URL without query strings or credentials.")
    parts = urlsplit(url)
    host = parts.netloc.lower()
    if (parts.scheme != "https" or not host or len(host) > 253 or not HOST_RE.fullmatch(parts.netloc)
            or host.endswith(BLOCKED_TLDS) or parts.query or not FRAG_RE.fullmatch(parts.fragment)):
        raise SettingsError("参考链接须为公开的 HTTPS 地址。", "Reference URL must be a public HTTPS URL.")
    return url


def normalize_reference(item):
    if not isinstance(item, dict):
        raise SettingsError("参考条目格式无效。", "Invalid reference item.")
    unknown = set(item) - {"label", "url", "note"}
    if unknown:
        raise SettingsError("参考条目包含未知字段。", "Reference item contains unknown fields.")
    url = validate_url(item.get("url", ""))
    label = _clean_text(item.get("label", ""), "参考名称", "Reference name", max_len=120, allow_empty=bool(url))
    if not label and url:
        label = urlsplit(url).netloc
    note = _clean_text(item.get("note", ""), "参考备注", "Reference note", max_len=200, allow_empty=True)
    return dict(label=label, url=url, note=note)


def _ref_key(ref):
    return (ref["url"].lower() if ref["url"] else "", ref["label"].casefold())


def normalize_references(items):
    if not isinstance(items, list):
        raise SettingsError("参考来源列表格式无效。", "References must be a list.")
    if len(items) > MAX_REFS:
        raise SettingsError(f"最多配置 {MAX_REFS} 个参考来源。", f"At most {MAX_REFS} references are allowed.")
    out = []
    seen = set()
    for raw in items:
        ref = normalize_reference(raw)
        key = _ref_key(ref)
        if key not in seen:
            seen.add(key)
            out.append(ref)
    return out


def normalize_excluded(items):
    if not isinstance(items, list):
        raise SettingsError("排除来源列表格式无效。", "Excluded references must be a list.")
    if len(items) > MAX_EXCLUDED:
        raise SettingsError(f"最多排除 {MAX_EXCLUDED} 个参考来源。", f"At most {MAX_EXCLUDED} excluded references are allowed.")
    out = []
    seen = set()
    for raw in items:
        text = _clean_text(raw, "排除来源", "Excluded reference", max_len=120)
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            out.append(text)
    return out


def default_research():
    return dict(
        webConsent="unasked",
        webConsentAt="",
        notifyOnRefresh=True,
        references=[],
        excludedReferences=[],
    )


def read_research(data):
    raw = data.get("research")
    if not isinstance(raw, dict):
        return default_research()
    consent = raw.get("webConsent", "unasked")
    if consent not in CONSENTS:
        consent = "unasked"
    stamp = raw.get("webConsentAt", "")
    if not isinstance(stamp, str) or (stamp and not STAMP_RE.fullmatch(stamp)) or consent == "unasked":
        stamp = ""
    notify = raw.get("notifyOnRefresh")
    if not isinstance(notify, bool):
        notify = True
    try:
        refs = normalize_references(raw.get("references", [])) if "references" in raw else []
    except SettingsError:
        refs = []
    try:
        excluded = normalize_excluded(raw.get("excludedReferences", [])) if "excludedReferences" in raw else []
    except SettingsError:
        excluded = []
    return dict(
        webConsent=consent,
        webConsentAt=stamp,
        notifyOnRefresh=notify,
        references=refs,
        excludedReferences=excluded,
    )


def apply_research(data, patch):
    if not isinstance(patch, dict):
        raise SettingsError("联网调研配置格式无效。", "Invalid research settings payload.")
    allowed = {"webConsent", "notifyOnRefresh", "references", "excludedReferences",
               "addRef", "removeRef", "addExcluded", "removeExcluded"}
    unknown = set(patch) - allowed
    if unknown:
        raise SettingsError("联网调研配置包含未知字段。", "Unknown research settings field.")
    current = read_research(data)
    if "webConsent" in patch:
        consent = patch["webConsent"]
        if consent not in CONSENTS:
            raise SettingsError("联网授权状态无效。", "Invalid web consent status.")
        if consent != current["webConsent"]:
            current["webConsent"] = consent
            current["webConsentAt"] = "" if consent == "unasked" else _now_utc()
        elif consent != "unasked" and not current["webConsentAt"]:
            current["webConsentAt"] = _now_utc()
    if "notifyOnRefresh" in patch:
        if not isinstance(patch["notifyOnRefresh"], bool):
            raise SettingsError("刷新通知开关格式无效。", "Invalid refresh notification toggle.")
        current["notifyOnRefresh"] = patch["notifyOnRefresh"]
    if "references" in patch:
        current["references"] = normalize_references(patch["references"])
    if "excludedReferences" in patch:
        current["excludedReferences"] = normalize_excluded(patch["excludedReferences"])
    if "addRef" in patch:
        ref = normalize_reference(patch["addRef"])
        key = _ref_key(ref)
        refs = [r for r in current["references"] if _ref_key(r) != key]
        refs.append(ref)
        current["references"] = normalize_references(refs)
    if "removeRef" in patch:
        target = _clean_text(patch["removeRef"], "参考来源", "Reference selector", max_len=1024).casefold()
        current["references"] = [
            r for r in current["references"]
            if r["label"].casefold() != target and r["url"].casefold() != target
        ]
    if "addExcluded" in patch:
        item = _clean_text(patch["addExcluded"], "排除来源", "Excluded reference", max_len=120)
        current["excludedReferences"] = normalize_excluded([*current["excludedReferences"], item])
    if "removeExcluded" in patch:
        target = _clean_text(patch["removeExcluded"], "排除来源", "Excluded reference", max_len=120).casefold()
        current["excludedReferences"] = [
            e for e in current["excludedReferences"] if e.casefold() != target
        ]
    data["research"] = current
    return current


def refresh_meta(data):
    state = read_research(data)
    return dict(
        state,
        needsConsent=state["webConsent"] == "unasked",
        silentAllowed=state["webConsent"] == "granted",
    )
