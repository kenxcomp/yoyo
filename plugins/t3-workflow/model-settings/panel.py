#!/usr/bin/env python3
"""Local T3 settings launcher and workflow adapter. Standard library only."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
import webbrowser

sys.dont_write_bytecode = True
import batches
from settings import SCOPES, WORKFLOW, Conflict, SettingsError, catalog, normalize, read

WEB = Path(__file__).resolve().parent / "web"
STATIC = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript"), "/i18n.js": ("i18n.js", "text/javascript"),
          "/profiles.js": ("profiles.js", "text/javascript"),
          "/profiles.css": ("profiles.css", "text/css"),
          "/profile-copy.js": ("profile-copy.js", "text/javascript"),
          "/ui-mode.js": ("ui-mode.js", "text/javascript"),
          "/elements.js": ("elements.js", "text/javascript")}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Do not persist URLs or local settings.

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def reply(self, status, content, mime="application/json"):
        if not isinstance(content, bytes):
            content = json.dumps(content, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; object-src 'none'; form-action 'none'")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def error_reply(self, status, zh, en):
        # The panel already chose one supported locale. Keep the choice request-local.
        language = self.headers.get("Accept-Language", "").lower().split("-", 1)[0]
        self.reply(status, {"error": en if language == "en" else zh})

    def handle_request(self, write=False):
        host = self.server.host
        if self.headers.get("Host") != host:
            return self.error_reply(403, "请使用原始面板地址。", "Use the original panel URL.")
        if not write and self.path in STATIC:
            file, mime = STATIC[self.path]
            return self.reply(200, (WEB / file).read_bytes(), mime)
        if self.path != "/api/state":
            return self.error_reply(404, "未找到此页面。", "Page not found.")
        token = self.headers.get("X-Panel-Token", "").encode()
        if (not secrets.compare_digest(token, self.server.token.encode())
                or (write and self.headers.get("Origin") != "http://" + host)):
            return self.error_reply(403, "面板链接无效，请重新打开。",
                                    "Invalid panel link. Reopen model settings in T3 Code.")
        try:
            if write:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 131072 or self.headers.get_content_type() != "application/json":
                    return self.error_reply(400, "请求过大或格式不正确。",
                                            "The request is too large or has an invalid format.")
                result = self.server.settings.change(json.loads(self.rfile.read(length)))
            else:
                result = self.server.settings.state(include_personal=False)
            self.server.last_active = time.monotonic()
            self.reply(200, result)
        except SettingsError as exc:
            self.error_reply(409 if isinstance(exc, Conflict) else 400, str(exc), exc.en)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            self.error_reply(400, "无法读取设置，请检查配置或请求格式。",
                             "Could not read settings. Check the configuration or request format.")
        except OSError:
            self.error_reply(500, "无法读写配置文件，请检查目录权限和磁盘空间。",
                             "Could not read or write settings. Check folder permissions and disk space.")

    def do_GET(self):
        self.handle_request()

    def do_POST(self):
        self.handle_request(True)


def server_for(settings):
    settings.state(include_personal=False)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.host = "127.0.0.1:" + str(server.server_port)
    server.token = secrets.token_urlsafe(32)
    server.settings = settings
    server.timeout = 1
    server.last_active = time.monotonic()
    return server


def load_caps(path):
    return json.load(sys.stdin) if path == "-" else read(Path(path))


def serve(args, settings):
    settings.models = catalog(load_caps(args.capabilities))
    with server_for(settings) as server:
        print(f"http://{server.host}/#{server.token}", flush=True)
        while time.monotonic() - server.last_active < args.idle:
            server.handle_request()


def panel_url(value):
    # Keep the exact loopback origin and the private fragment generated by serve().
    if not isinstance(value, str):
        raise ValueError("缺少本地面板链接。")
    # token_urlsafe(32) produces 43 unpadded characters.
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/#[A-Za-z0-9_-]{43}", value)
    if not match or int(match[1]) > 65535:
        raise ValueError("无效的本地面板链接。")
    return value


def open_external(url):
    if not webbrowser.open(url):
        raise ValueError("无法打开系统浏览器。")


def launch(args):
    # Transfer only the catalogue via a private pipe. The detached server exits on idle.
    caps = load_caps(args.capabilities)
    catalog(caps)
    cmd = [sys.executable, str(Path(__file__).resolve()), "serve", "--repo", args.repo,
           "--thread", args.thread, "--task", args.task, "--scope", args.scope,
           "--idle", str(args.idle), "--capabilities", "-"]
    proc = subprocess.Popen(cmd, start_new_session=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    try:
        json.dump(caps, proc.stdin)
        proc.stdin.close()
        line = proc.stdout.readline().strip()
        if not line.startswith("http://127.0.0.1:"):
            raise ValueError(line or "面板启动失败。")
        url = panel_url(line)
    except BaseException:
        proc.terminate()
        raise
    finally:
        proc.stdout.close()
    if args.t3_preview:
        # Only the calling agent can invoke preview_open in the current T3 thread.
        print(json.dumps({"url": url, "open": True, "reuseExistingTab": False}), flush=True)
    else:
        print(url, flush=True)
        if not args.no_browser:
            open_external(url)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("open-external", help="Open an existing T3 panel from its private launch JSON on stdin")
    refresh = commands.add_parser("refresh-status", help="Check whether to request fresh evidence")
    refresh.add_argument("--capabilities", required=True)
    res_cmd = commands.add_parser("research", help="Inspect or update web research consent, notifications and references")
    res_actions = res_cmd.add_subparsers(dest="research_action", required=True)
    res_actions.add_parser("show", help="Show saved web research preferences")
    res_consent = res_actions.add_parser("set-consent", help="Set web research consent (unasked, granted, denied)")
    res_consent.add_argument("status", choices=("unasked", "granted", "denied"))
    res_notify = res_actions.add_parser("set-notify", help="Toggle post-refresh notification preference")
    res_notify.add_argument("enabled", choices=("on", "off"))
    res_add = res_actions.add_parser("add-ref", help="Add or update a preferred benchmark reference")
    res_add.add_argument("--label", default="")
    res_add.add_argument("--url", default="")
    res_add.add_argument("--note", default="")
    res_rm = res_actions.add_parser("remove-ref", help="Remove a preferred benchmark reference by label or URL")
    res_rm.add_argument("match")
    res_ex = res_actions.add_parser("exclude-ref", help="Exclude or deprioritize a benchmark reference")
    res_ex.add_argument("name")
    res_unex = res_actions.add_parser("unexclude-ref", help="Remove a benchmark from excluded references")
    res_unex.add_argument("name")
    res_set = res_actions.add_parser("set", help="Replace or patch research preferences from JSON")
    res_src = res_set.add_mutually_exclusive_group(required=True)
    res_src.add_argument("--json", dest="payload")
    res_src.add_argument("--stdin", action="store_true")
    ui_cmd = commands.add_parser("ui-design", help="Inspect or update UI design mode (dual-model or external-handoff)")
    ui_actions = ui_cmd.add_subparsers(dest="ui_action", required=True)
    for ui_act in ("show", "set"):
        uc = ui_actions.add_parser(ui_act)
        uc.add_argument("--repo", default=os.getcwd())
        uc.add_argument("--thread")
        uc.add_argument("--task")
        uc.add_argument("--workflow", "--snapshot")
        if ui_act == "set":
            uc.add_argument("--scope", choices=SCOPES, default="project")
            uc.add_argument("--mode", choices=("dual-model", "external-handoff", "inherit"))
            prompt_grp = uc.add_mutually_exclusive_group()
            prompt_grp.add_argument("--prompt", help="Optional extra instructions appended to external UI prompts")
            prompt_grp.add_argument("--clear-prompt", action="store_true",
                                    help="Remove prompt note override at this scope and inherit")
    dg = commands.add_parser("downgrade-role", help="Idempotently strip a newer role for safe legacy rollback")
    dg.add_argument("role", choices=("DISPATCHER",))
    dg.add_argument("--repo", default=os.getcwd())
    dg.add_argument("--capabilities", help="optional live capabilities JSON for exact runtime resolvability check")
    for name in ("open", "serve", "resolve", "batch", "config-show", "handoff"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--repo", default=os.getcwd())
        cmd.add_argument("--thread")
        cmd.add_argument("--task")
        if name in ("serve", "open"):
            cmd.add_argument("--scope", choices=SCOPES, default="project")
            cmd.add_argument("--idle", type=int, default=1800)
            cmd.add_argument("--capabilities", required=True)
            browser = cmd.add_mutually_exclusive_group()
            browser.add_argument("--no-browser", action="store_true")
            if name == "open":
                browser.add_argument("--t3-preview", action="store_true",
                                     help="Return private preview_open arguments without opening a browser")
        if name in ("resolve", "config-show", "batch", "open"):
            cmd.add_argument("--workflow", "--snapshot")
        if name in ("resolve", "batch"):
            cmd.add_argument("--capabilities", required=name == "batch")
            cmd.add_argument("--override", help="Explicit JSON role selections")
        if name == "config-show":
            cmd.add_argument("--kind", choices=("plan", "cr"), required=True)
            cmd.add_argument("--script", required=True)
        if name == "batch":
            cmd.add_argument("--id", required=True)
            cmd.add_argument("--roles", required=True)
            cmd.add_argument("--group", help="optional Project Group ID to embed in _routing.groupId")
            cmd.add_argument("--complex", action="store_true")
            cmd.add_argument("--script")
        if name in ("batch", "config-show"):
            cmd.add_argument("args", nargs=argparse.REMAINDER)
    return parser.parse_args()


def main():
    args = parse_args()
    if args.command == "downgrade-role":
        import downgrade
        live_models = catalog(load_caps(args.capabilities)) if args.capabilities else None
        print(json.dumps(downgrade.downgrade_role(args.role, repo=args.repo, models=live_models), ensure_ascii=False))
        return
    if args.command == "refresh-status":
        import profiles
        import research
        from settings import Settings
        data = Settings(Path.cwd(), scope="global").load()
        result = profiles.ranking(catalog(load_caps(args.capabilities)))
        payload = {**profiles.refresh_status(result, data), "research": research.refresh_meta(data)}
        print(json.dumps(payload, ensure_ascii=False))
        return
    if args.command == "research":
        import research
        from settings import Settings
        store = Settings(Path.cwd(), scope="global")
        act = args.research_action
        if act == "show":
            print(json.dumps(research.refresh_meta(store.load()), ensure_ascii=False))
            return
        if act == "set-consent":
            patch = {"webConsent": args.status}
        elif act == "set-notify":
            patch = {"notifyOnRefresh": args.enabled == "on"}
        elif act == "add-ref":
            patch = {"addRef": {"label": args.label, "url": args.url, "note": args.note}}
        elif act == "remove-ref":
            patch = {"removeRef": args.match}
        elif act == "exclude-ref":
            patch = {"addExcluded": args.name}
        elif act == "unexclude-ref":
            patch = {"removeExcluded": args.name}
        else:
            raw_json = sys.stdin.read() if args.stdin else args.payload
            patch = json.loads(raw_json)
        with store.locked():
            data = store.load()
            research.apply_research(data, patch)
            store.write(data)
        print(json.dumps(research.refresh_meta(data), ensure_ascii=False))
        return
    if args.command == "ui-design":
        import profiles
        from policy.preferences import _UNSET, read_preferences, save_preferences
        if not Path(args.repo).is_dir():
            raise ValueError("项目目录不存在。")
        settings, _pins = batches.context(args)
        prefs = read_preferences(settings.keys)
        if args.ui_action == "show":
            out = {
                "effective": {
                    "uiDesign": prefs["effective"]["uiDesign"],
                    "uiDesignPrompt": prefs["effective"]["uiDesignPrompt"],
                },
                "layers": {
                    s: {k: v for k, v in prefs["layers"][s].items() if k in ("uiDesign", "uiDesignPrompt")}
                    for s in SCOPES
                },
            }
            print(json.dumps(out, ensure_ascii=False))
            return
        if args.mode is None and args.prompt is None and not args.clear_prompt:
            raise ValueError("请指定 --mode、--prompt 或 --clear-prompt。")
        ui_design = _UNSET if args.mode is None else (None if args.mode == "inherit" else args.mode)
        ui_prompt = _UNSET
        if args.clear_prompt:
            ui_prompt = None
        elif args.prompt is not None:
            ui_prompt = args.prompt
        updated = save_preferences(
            settings.keys,
            revision=prefs["revision"],
            scope=args.scope,
            ui_design=ui_design,
            ui_design_prompt=ui_prompt,
        )
        out = {
            "scope": args.scope,
            "effective": {
                "uiDesign": updated["effective"]["uiDesign"],
                "uiDesignPrompt": updated["effective"]["uiDesignPrompt"],
            },
            "layers": {
                s: {k: v for k, v in updated["layers"][s].items() if k in ("uiDesign", "uiDesignPrompt")}
                for s in SCOPES
            },
        }
        print(json.dumps(out, ensure_ascii=False))
        return
    if args.command == "open-external":
        payload = json.load(sys.stdin)
        open_external(panel_url(payload.get("url") if isinstance(payload, dict) else None))
        return
    if args.command != "handoff" and not Path(args.repo).is_dir():
        raise ValueError("项目目录不存在。")
    if args.command in ("serve", "open") and not 30 <= args.idle <= 86400:
        raise ValueError("空闲超时应在 30 至 86400 秒之间。")
    settings, pins = batches.context(args)
    args.thread, args.task = settings.thread, settings.task
    if args.command == "open":
        launch(args)
    elif args.command == "serve":
        serve(args, settings)
    elif args.command == "handoff":
        role = None
        for layer in settings.layers(settings.load()).values():
            if "HANDOFF" in layer:
                role = normalize({"HANDOFF": layer["HANDOFF"]})["HANDOFF"]
        if role:
            option = role["effortKey"] + "=" + role["effort"] if role["effort"] else ""
            print(role["provider"], role["model"], option, sep="\t")
    elif args.command == "resolve":
        models = settings.models = catalog(load_caps(args.capabilities)) if args.capabilities else None
        roles = {**WORKFLOW, **settings.overrides(pins=pins), **pins}
        print(json.dumps(normalize(roles, models), ensure_ascii=False))
    elif args.command == "batch":
        print(json.dumps(batches.batch(args, settings, pins), ensure_ascii=False))
    else:
        extra = args.args[1:] if args.args[:1] == ["--"] else args.args
        result = batches.native_config(args.kind, args.script, settings, pins, extra)
        print(result.stdout, end="")
        return result.returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyError, ValueError, TypeError, OSError, AttributeError, subprocess.SubprocessError) as exc:
        print(f"t3-model-settings: {exc}", file=sys.stderr)
        sys.exit(2)
