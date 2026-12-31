"""Local model preferences. Existing plan/CR settings remain owned by their plugins."""
from contextlib import contextmanager
import copy
import fcntl
from functools import cached_property
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

SCOPES = ("global", "project", "thread", "task")
GROUPS = {"DESIGNERS", "PLAN_COUNCIL", "CR_COUNCIL"}
EFFORTS = ("reasoningEffort", "thought_level", "effort")
SAFE_ID = re.compile(r"[\w.][\w./+-]*")


class SettingsError(ValueError):
    """User-facing validation failure. The CLI keeps its original Chinese text."""
    def __init__(self, zh, en):
        super().__init__(zh)
        self.en = en


class Conflict(SettingsError):
    pass


def member(provider, model, effort="high"):
    return dict(provider=provider, model=model, effort=effort,
                effortKey={"codex": "reasoningEffort", "claudeAgent": "effort",
                           "antigravity": "thought_level"}[provider])


NEON = member("antigravity", "gemini-4-neon")
OPUS = member("claudeAgent", "claude-opus-5-5")
SOL = member("codex", "gpt-6.2-sol")
WORKFLOW = dict(DISPATCHER=NEON, HANDOFF=NEON, HOST=NEON, UI_A=NEON, UI_B=OPUS,
                BLUE=OPUS, RED=member("antigravity", "gemini-4-hydrogen"),
                RED_LOGIC=SOL, ARBITER=SOL)
DEFAULTS = dict(WORKFLOW, DESIGNERS=[NEON, OPUS, SOL], JUDGE=SOL,
                PLAN_REVIEWER=SOL, PLAN_COUNCIL=[NEON, OPUS, SOL],
                CR_REVIEWER=member("codex", "gpt-6.2-sol", "medium"),
                CR_COUNCIL=[NEON, OPUS, SOL])


ACCESS_STATES = ("subscribed", "unsubscribed", "unauthorized", "temporary", "unknown")


def catalog(caps):
    models = {}
    for provider in caps["providers"]:
        pid = provider["providerInstanceId"]
        if not provider.get("canRunChildTask") or (
                pid != caps.get("inheritedProviderInstanceId")
                and not provider.get("canRunCrossProviderChildTask", True)):
            continue
        for model in provider["models"]:
            mid = model["id"]
            if not SAFE_ID.fullmatch(pid) or "/" in pid or not SAFE_ID.fullmatch(mid):
                continue
            option = next((o for o in model.get("options") or [] if o["id"] in EFFORTS), {})
            values = [v for v in option.get("values", []) if isinstance(v, str)]
            default = option.get("default")
            raw_provider_access = provider.get("access")
            raw_model_access = model.get("access")
            states = [v for v in (raw_provider_access, raw_model_access) if v is not None]
            denial = next((v for v in ("unauthorized", "unsubscribed", "temporary") if v in states), None)
            if not states:
                # Enabled runnable T3 Code provider with access omitted -> auto-detected;
                # users can still exclude pay-as-you-go providers locally as fallback.
                access, access_source = "subscribed", "t3-provider"
            elif denial:
                access, access_source = denial, "explicit"
            elif any(v not in ACCESS_STATES for v in states):
                # An unrecognized label at either level fails closed, even beside "subscribed".
                access, access_source = "unknown", "explicit"
            else:
                access = raw_model_access if raw_model_access is not None else raw_provider_access
                access_source = "explicit"
            restricted = [item["roles"] for item in (provider, model) if "roles" in item]
            models[pid, mid] = dict(provider=pid, providerLabel=provider.get("displayName") or pid,
                                    model=mid, label=model.get("label") or mid,
                                    access=access, accessSource=access_source,
                                    version=model.get("version") or mid,
                                    verifiedDefault=default if default in values else "",
                                    efforts=values, effortKey=option.get("id", ""),
                                    defaultEffort=default if default in values else next(iter(values), ""))
            if restricted:
                allowed = set(DEFAULTS) | {"COORDINATOR"}
                for roles in restricted:
                    if not isinstance(roles, list):
                        allowed.clear()
                        break
                    allowed.intersection_update(role for role in roles if isinstance(role, str))
                models[pid, mid]["roles"] = sorted(allowed)
    if not models:
        raise ValueError("T3 未返回可用模型，请检查服务商连接并重新打开面板。")
    return models


def supported(spec, role):
    # Explicit custom selections can name a metered model. They cannot override
    # a disabled route or a role restriction reported by the live host.
    return bool(spec and spec.get("access") not in ("unauthorized", "temporary")
                and ("roles" not in spec or role in spec["roles"]))


def normalize(roles, models=None):
    if not isinstance(roles, dict) or roles.keys() - DEFAULTS.keys():
        raise SettingsError("包含未知的模型角色。", "Unknown model role.")

    def one(item, role):
        if not isinstance(item, dict):
            raise SettingsError("模型配置格式无效。", "Invalid model configuration.")
        pid, mid, effort = (item.get(k, "") for k in ("provider", "model", "effort"))
        if (not all(isinstance(s, str) for s in (pid, mid, effort))
                or not SAFE_ID.fullmatch(pid) or "/" in pid or not SAFE_ID.fullmatch(mid)
                or (effort and not SAFE_ID.fullmatch(effort))):
            raise SettingsError("模型或推理强度格式无效。", "Invalid model or reasoning effort format.")
        key = item.get("effortKey", "")
        if models is not None:
            spec = models.get((pid, mid))
            if not supported(spec, role) or effort not in (spec["efforts"] or [""]):
                raise SettingsError(f"{pid} / {mid} 的模型或推理强度不可用，请重新选择。",
                                    f"Choose an available model and reasoning effort for {pid} / {mid}.")
            key = spec["effortKey"]
        if key not in ("", *EFFORTS) or (effort and not key):
            raise SettingsError(f"{pid} / {mid} 的推理参数无效。",
                                f"Invalid reasoning effort option for {pid} / {mid}.")
        return dict(provider=pid, model=mid, effort=effort, effortKey=key)

    result = {}
    for role, value in roles.items():
        if role not in GROUPS:
            result[role] = one(value, role)
            continue
        if not isinstance(value, list) or not 1 <= len(value) <= 8:
            raise SettingsError("评审组应包含 1 至 8 个模型。", "Select 1 to 8 models for the review group.")
        if role == "DESIGNERS" and len(value) != 3:
            raise SettingsError("三方规划需要 3 个不同的模型。", "Tri-Plan requires 3 distinct models.")
        group = [one(item, role) for item in value]
        if len({(m["provider"], m["model"]) for m in group}) != len(group):
            raise SettingsError("同组内不能重复选择同一服务商的同一模型。",
                                "Choose each provider and model combination only once per group.")
        result[role] = group
    return result


def read(path, fallback=None):
    try:
        with path.open(encoding="utf-8") as f:
            value = json.load(f)
    except FileNotFoundError:
        if fallback is None:
            raise
        return fallback
    if not isinstance(value, dict):
        raise SettingsError(f"{path.name} 应为 JSON 对象。", f"{path.name} must contain a JSON object.")
    return value


def legacy(repo, kind=None):
    user, project = {}, {}
    for plugin, council, reviewers, prefix in (
        ("t3-tri-plan", "reviewCouncil", "members", "PLAN"),
        ("t3-cr-loop", "council", "reviewers", "CR"),
    ):
        if kind and prefix.lower() != kind:
            continue
        env = plugin.replace("-", "_").upper() + "_CONFIG"
        path = Path(os.getenv(env) or Path.home() / ".config" / plugin / "config.json")
        sources = [(user, path), (project, repo / f".{plugin}.json")]
        for dest, source in sources:
            cfg = read(source, {})
            def spec(s, group=None):
                effort = (group["unifiedEffort"] if group and group.get("effortMode") == "unified"
                          else s.get("effort", ""))
                return dict(provider=s["providerInstanceId"], model=s["model"],
                            effort=effort, effortKey=s.get("effortKey", ""))
            if cfg.get("defaultReviewer"):
                dest[prefix + "_REVIEWER"] = spec(cfg["defaultReviewer"])
            if cfg.get(council):
                group = cfg[council]
                dest[prefix + "_COUNCIL"] = [spec(s, group) for s in group[reviewers]]
            if prefix == "PLAN":
                if cfg.get("designers"):
                    group = cfg["designers"]
                    dest["DESIGNERS"] = [spec(s, group) for s in group["members"]]
                if cfg.get("judge"):
                    dest["JUDGE"] = spec(cfg["judge"])
    if "JUDGE" not in user:
        if "PLAN_REVIEWER" in user:
            user["JUDGE"] = user["PLAN_REVIEWER"]
        if "PLAN_REVIEWER" in project:
            project.setdefault("JUDGE", project["PLAN_REVIEWER"])
    return {"global": {**DEFAULTS, **user}, "project": project, "nativeRoles": sorted(user)}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def identify(repo):
    if not repo.is_dir():
        return None
    result = subprocess.run(["git", "-C", str(repo), "rev-parse", "--git-common-dir"],
                            text=True, capture_output=True, timeout=5,
                            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
    return str((repo / result.stdout.strip()).resolve() if not result.returncode else repo)


class Settings:
    def __init__(self, repo, thread="", task="", scope=None, models=None):
        self.path = Path.home() / ".config/t3-workflow/model-settings.json"
        self.repo = Path(repo).expanduser().resolve()
        identity = identify(self.repo)
        # A task belongs to one coordinator. Never persist a key that batch
        # dispatch cannot look up, even if a client submits an incomplete scope.
        if not identity or not thread:
            task = ""
        self.keys = {"project": digest(identity) if identity else "",
                     "thread": digest([identity, thread]) if identity and thread else "",
                     "task": digest([identity, thread, task]) if identity and task else ""}
        self.thread, self.task, self.models = thread, task, models
        self.scope = scope or ("task" if task else "thread" if thread else "project")
        if not self.keys.get(self.scope, self.scope == "global"):
            raise ValueError("此范围缺少项目、统筹线程或任务标识。")

    @cached_property
    def git_project_key(self):
        """The project key of the cleanup profiles. Unlike `keys`, it is empty for a folder outside of Git."""
        import profiles  # It puts the plugin root on the import path.
        from communication.state import project_key
        try:
            return project_key(self.repo)
        except (ValueError, OSError, subprocess.SubprocessError):
            return ""

    def load(self):
        empty = {"version": 1, "global": {}, "projects": {}, "threads": {}, "tasks": {}, "presets": {}}
        if self.path.is_symlink():
            raise SettingsError("配置文件不能是符号链接。", "The settings file cannot be a symbolic link.")
        data = read(self.path, empty)
        if data.get("version") != 1 or not all(isinstance(data.get(k), dict) for k in empty if k != "version"):
            raise SettingsError("模型设置版本或格式无效，已保留原文件。",
                                "Invalid settings version or format. The original file is unchanged.")
        return data

    def layers(self, data):
        layers = {"global": data["global"]}
        for scope, key in self.keys.items():
            layers[scope] = data[scope + "s"].get(key, {}) if key else {}
        return layers

    def overrides(self, ignore_project=False, kind=None, data=None, pins=(), wanted=None, validator=None):
        import profiles
        data = self.load() if data is None else data
        if wanted is not None and any(p.get("follow") for p in profiles.active(data, self.keys).values()):
            # Serialize a newly followed choice with UI writes and competing
            # batches. Validate final dispatch invariants BEFORE freezing updates to disk.
            with self.locked():
                data = self.load()
                result = self._resolve(ignore_project, kind, data, pins, wanted)
                if validator is not None:
                    validator(result)
                if self.profile_info["updates"]:
                    ui_scopes = [sc for sc, ch in self.profile_info["updates"].items()
                                 if "UI_A" in ch or "UI_B" in ch]
                    if ui_scopes:
                        proposed = copy.deepcopy(data)
                        profiles.freeze_updates(self, proposed, self.profile_info)
                        lowest = min(ui_scopes, key=SCOPES.index)
                        if profiles._ui_pair_collides_for_data(self, proposed, lowest):
                            raise ValueError("UI_A 和 UI_B 的跟随更新会在持久化范围产生重复模型，已暂停落盘。请调整模型设置后再重试。")
                    profiles.freeze_updates(self, data, self.profile_info)
                    self.write(data)
                return result
        result = self._resolve(ignore_project, kind, data, pins, wanted)
        if validator is not None:
            validator(result)
        return result

    def _resolve(self, ignore_project, kind, data, pins, wanted):
        import profiles
        layers = self.layers(data)
        if kind:
            relevant = WORKFLOW if kind == "workflow" else {"CR_REVIEWER", "CR_COUNCIL"}
            if kind == "plan":
                relevant = {"JUDGE", "DESIGNERS", "PLAN_REVIEWER", "PLAN_COUNCIL"}
            layers = {scope: {k: v for k, v in roles.items() if k in relevant}
                      for scope, roles in layers.items()}
        if not ignore_project and layers["global"].keys() - WORKFLOW.keys():
            layers["global"] = layers["global"].copy()
            for role in legacy(self.repo, kind)["project"]:
                layers["global"].pop(role, None)
        roles = set(DEFAULTS if wanted is None else wanted) - set(pins)
        if kind:
            roles.intersection_update(relevant)
        self.profile_info = profiles.resolve(self, data, layers, roles)
        result = layers["global"].copy()
        for level in SCOPES[1:]:
            result.update(layers[level])
        return normalize(result)

    def state(self, data=None, *, include_personal=True, refresh_personal=True):
        if data is None:
            data = self.load()
        import profiles
        base = legacy(self.repo)
        layers = self.layers(data)
        metadata = profiles.panel_state(self, data, layers,
                                        include_personal=include_personal,
                                        refresh_personal=refresh_personal)
        return dict(revision=digest([data, base]), project=str(self.repo), thread=self.thread,
                    task=self.task, scope=self.scope, models=list(self.models.values()),
                    layers=layers, base=base, presets=data["presets"], **metadata)

    def change(self, request, *, wait=None, start=None, revision_only=False):
        """wait: seconds until a held lock is reported as busy. start: called once under the lock, before the write; it
        may raise. revision_only: return only the new revision, which needs no catalog."""
        if not isinstance(request, dict):
            raise SettingsError("请求格式无效。", "Invalid request format.")
        import profiles
        action = request.get("action")
        if action == "preview":
            models = profiles.checked_catalog(self.models, self.load())
            problem = request.get("problem", "routine")
            result = profiles.ranking(models, request.get("version"), problem)
            latest = profiles.ranking(models, problem=problem)
            if result["version"] != latest["version"]:
                result["active"] = latest
            return result
        if action == "policy":
            return profiles.set_preferences(self, request)
        if action == "cleanup":
            return profiles.set_cleanup(self, request)
        if action == "personalPreview":
            data = self.load()
            models = profiles.checked_catalog(self.models, data)
            try:
                return dict(personal=profiles.personal(self, data, models, refresh=True, strict=True))
            except Exception as exc:
                raise SettingsError("无法读取本机观测库，请检查目录权限后重试。",
                                    "Could not read local observation store. Check permissions and retry.") from exc
        with self.locked(wait):
            data = self.load()
            if digest([data, legacy(self.repo)]) != request.get("revision"):
                raise Conflict("设置已在别处更改，请刷新后重试。",
                               "Settings changed elsewhere. Reload and try again.")
            if action in ("save", "profile", "personal", "rollback", "autoCheck", "confirm", "research"):
                profiles.modify(self, data, request)
            elif action in ("preset", "delete"):
                name = request["name"]
                if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 40
                        or name != name.strip() or not name.isprintable()
                        or name in ("__proto__", "prototype", "constructor")):
                    raise SettingsError("请输入 1 至 40 个字符的预设名称。",
                                        "Enter a valid preset name of 1 to 40 characters.")
                if action == "preset":
                    data["presets"][name] = normalize(request["roles"], self.models)
                else:
                    data["presets"].pop(name, None)
            else:
                raise SettingsError("未知操作。", "Unknown action.")
            if start:
                start()
            self.write(data)
            if revision_only:
                return digest([data, legacy(self.repo)])
        # Recompute response state outside the settings write lock without rescanning observation logs.
        return self.state(data, include_personal=bool(getattr(self, "_personal_raw", None)), refresh_personal=False)

    @contextmanager
    def locked(self, wait=None):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+b") as lock:
            if wait is None:
                fcntl.flock(lock, fcntl.LOCK_EX)
            else:
                from communication.group_store import wait_flock
                wait_flock(lock, "model_settings", timeout=wait)
            yield

    def copy_scope_layer_if_absent(self, scope, src_key, dst_key):
        """One-time copy of unbound thread overrides into a new Project Group scope (I-2)."""
        if scope not in ("thread", "task") or not src_key or not dst_key or src_key == dst_key:
            return False
        bucket = scope + "s"
        with self.locked():
            data = self.load()
            if dst_key in data[bucket] or dst_key in data.get("profiles", {}):
                return False
            src_roles = data[bucket].get(src_key)
            src_profile = data.get("profiles", {}).get(src_key)
            if not src_roles and not src_profile:
                return False
            if src_roles:
                data[bucket][dst_key] = copy.deepcopy(src_roles)
            if src_profile:
                data.setdefault("profiles", {})[dst_key] = copy.deepcopy(src_profile)
            self.write(data)
            return True

    def write(self, data):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                         delete=False) as f:
            try:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
                os.replace(f.name, self.path)
            finally:
                Path(f.name).unlink(missing_ok=True)
