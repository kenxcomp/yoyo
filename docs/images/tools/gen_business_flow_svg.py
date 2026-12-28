#!/usr/bin/env python3
"""Generate the bilingual Yoyo business-flow swimlane SVGs (static, no JS).

Edit the content in TEXT (both languages), LAYOUT and EDGES, then regenerate
both files from the repository root:

    python3 -B docs/images/tools/gen_business_flow_svg.py

The output goes to docs/images/ unless another directory is passed. Text is
wrapped with estimated glyph widths, so preview both SVGs after changing copy.
"""
import os
import re
import sys
from xml.sax.saxutils import escape

W = 1280
MX = 48
GUTTER = 34
GAP = 28
COLW = (W - 2 * MX - GUTTER - GAP * 5) / 5
ROW_GAP = 24
PAD = 12
TITLE_H = 20
LINE_H = 18
BODY_FS = 12.5
TITLE_FS = 14

C = dict(bg="#16171d", stroke="#34363f", card="#1c1d25", text="#f3f3ef", muted="#a5a7b2",
         dim="#6b6d78", band="#1e1f27", edge="#8a8c97", amber="#ffd27a", lime="#c9ff5c")
LANE = {"u": "#f3f3ef", "c": "#c9ff5c", "d": "#8f82ff", "w": "#6fd3ff", "s": "#ffd27a"}
LANE_ORDER = "ucdws"

SANS = "-apple-system, BlinkMacSystemFont, 'Segoe UI', 'Helvetica Neue', Arial, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans CJK SC', sans-serif"
MONO = "ui-monospace, SFMono-Regular, 'SF Mono', Menlo, Consolas, 'Liberation Mono', 'PingFang SC', 'Microsoft YaHei', monospace"

# ---------------------------------------------------------------- content
LAYOUT = [  # id, lane, rowStart, rowEnd(exclusive), num, style
    ("u1", "u", 2, 3, "1", ""), ("u2", "u", 3, 4, "2", ""), ("s1", "s", 3, 4, "", "data"),
    ("u3", "u", 4, 5, "3", ""), ("c1", "c", 4, 5, "4", ""), ("d1", "d", 4, 5, "5", ""),
    ("u4", "u", 5, 6, "7", ""), ("c2", "c", 5, 6, "6", ""),
    ("u5", "u", 6, 7, "9", ""), ("c3", "c", 6, 7, "8", ""),
    ("c4", "c", 7, 8, "10", ""), ("d2", "d", 7, 8, "11", ""), ("s3", "s", 7, 8, "", "data"),
    ("d3", "d", 8, 12, "12", ""), ("w1", "w", 8, 9, "", ""), ("s4", "s", 8, 12, "", "data"),
    ("u6", "u", 9, 10, "14", ""), ("c5", "c", 9, 10, "13", "gate"), ("w2", "w", 9, 10, "", ""),
    ("w3", "w", 10, 11, "", ""), ("w4", "w", 11, 12, "", "alt"),
    ("u7", "u", 12, 13, "17", ""), ("c6", "c", 12, 13, "16", ""), ("d4", "d", 12, 13, "15", ""),
    ("u8", "u", 13, 14, "18", ""),
    ("u9", "u", 14, 15, "19", ""), ("s5", "s", 14, 15, "", "data"),
]
PHASES = [(2, 4), (4, 5), (5, 7), (7, 8), (8, 12), (12, 14), (14, 15)]

EDGES = [
    ("u1", "u2", "v", {}), ("u2", "s1", "h", {"dash": 1, "label": "L_panel"}), ("u2", "u3", "v", {}),
    ("u3", "c1", "h", {}), ("c1", "d1", "h", {}), ("c1", "c2", "v", {}),
    ("c2", "u4", "h", {"both": 1}), ("c2", "c3", "v", {}), ("c3", "u5", "h", {"both": 1}),
    ("c3", "c4", "v", {}), ("c4", "d2", "h", {}),
    ("d2", "s3", "h", {"dash": 1, "dy": -16, "label": "L_writer"}), ("d2", "w1", "hv", {"dy": 16}),
    ("d3", "w1", "h", {"both": 1}), ("d3", "w2", "h", {"both": 1}), ("d3", "w3", "h", {"both": 1}),
    ("d3", "w4", "h", {"dash": 1}), ("w1", "w2", "v", {}), ("w2", "w3", "v", {}),
    ("d3", "c5", "h", {}), ("c5", "u6", "h", {"both": 1}), ("w2", "s4", "h", {"dash": 1}),
    ("d3", "d4", "v", {}), ("d4", "c6", "h", {}), ("c6", "u7", "h", {}),
    ("u7", "u8", "v", {}), ("u8", "u9", "v", {}),
    ("u9", "s5", "h", {"dash": 1, "label": "L_metrics"}), ("s4", "s5", "v", {"dash": 1}),
]

TEXT = {
    "zh": {
        "eyebrow": "YOYO · 业务交互图",
        "title": "安装 Yoyo 之后，一个需求怎样走完",
        "subtitle": "从安装、配置模型到发起任务、分阶段执行、交付与复盘。你只和自由主窗口对话，后台调度器负责派发与推进。",
        "desc": "安装 Yoyo 后的业务交互泳道图：用户安装并配置模型，在自由主窗口发起任务并完成访谈与确认；主窗口提交契约命令，后台调度器派发批次并编排 Plan、Implement、CR & PR 三阶段或 Direct/Standard 单线程通道；决策门推回用户或自主模式；交付核验后汇报里程碑，用户验收合并、清理并复盘。",
        "phases": ["安装配置", "发起", "澄清确认", "派发", "分阶段执行", "交付收尾", "复盘"],
        "lanes": [("用户", "T3 Code 对话"), ("自由主窗口", "branch-coordinator"), ("后台调度器", "branch-dispatcher"),
                  ("执行 Agent", "各阶段技能 / Worker"), ("本机数据", "面板 · 状态 · 统计")],
        "L_panel": "打开面板并保存", "L_writer": "唯一写入", "L_metrics": "读取本机统计",
        "legend": ["用户操作", "主窗口统筹", "后台调度", "执行阶段", "本机数据", "主流程", "数据读写 / 可选路径", "决策门"],
        "note": "三个插件的技能也可单独调用，不经过统筹：例如在功能分支直接运行 `/t3-cr-loop`，或在有 `.trellis/` 的项目里运行 `/t3-tri-plan`。同时有多个统筹时，可选用 `/t3-kerrigan` 在一个线程里集中跟进。",
        "nodes": {
            "u1": ("安装 Yoyo", "克隆仓库，逐个运行 3 个插件的 `install-skills.sh`，`--check` 得到 15 行 OK，再 Restart agent session"),
            "u2": ("配置模型", "输入 `/t3-model-settings`，为各角色选模型和推理强度"),
            "s1": ("模型设置面板", "15 角色 × 4 范围（全局 / 项目 / 项目组 / 任务）与命名预设，只监听本机回环"),
            "u3": ("发起任务", "用 `/t3-branch-coordinator` 描述需求；或在外部 Agent 用 `/t3-handoff` 交接定稿设计"),
            "c1": ("建立项目组", "在目标分支建立或绑定项目组，生成不可变的 `groupScopeId`"),
            "d1": ("启动调度器", "与项目组 1:1 配对的后台线程，接收初始化指针"),
            "c2": ("需求访谈", "先读代码与影响面，再按设计树每轮问 1 题并附推荐答案"),
            "u4": ("回答与取舍", "只回答代码里查不到的产品取舍与风险问题"),
            "c3": ("签收与定档", "有界面分歧时双模型出稿供签收；判定 Direct / Standard / Deep / Critical"),
            "u5": ("确认卡片", "确认范围、档位与授权"),
            "c4": ("提交契约命令", "只提交落盘的交接指针，不直接写流程状态"),
            "d2": ("派发批次", "作为唯一写入者记录流程；按批次读取最新模型设置后启动 Worker"),
            "s3": ("流程状态", "`t3-flow-v1`、项目组目录、选型回执，存于 Git 公共目录并加锁"),
            "d3": ("阶段编排", "核验每阶段回执、工作树、HEAD 和授权，满足条件即静默推进下一阶段。\n\n重复消息没有副作用；证据缺失或状态变化时暂停并保留原始证据。"),
            "w1": ("① Plan", "`/t3-tri-plan`：3 模型盲设计 → 匿名评委锁定 → 设计评审 → 激活"),
            "c5": ("决策门", "范围外问题、高风险选择推回主窗口"),
            "u6": ("拍板", "或开启 `/t3-autonomous-mode`，按推荐自动处理并留审计"),
            "w2": ("② Implement", "`/t3-tdd-adversarial`：Blue 实现与单测 ∥ Red 独立集成测试，逐项先红后绿"),
            "w3": ("③ CR & PR", "`/t3-cr-loop`：多模型首轮审查 → 修复复核至收敛 → 本地停止 / 合并 / PR"),
            "w4": ("Direct / Standard", "单线程：短计划 → 实现 → 验证（Standard 加独立复审），替代 ①–③"),
            "s4": ("本机统计", "可选，默认关闭。脱敏记录交接、重试、评审贡献和用量。"),
            "d4": ("交付核验", "干净 HEAD、对应 SHA 的完整测试、审查结论、远端回读；按设计稿实现的界面还需视觉评审 PASS 或豁免"),
            "c6": ("里程碑汇报", "结构化摘要与 PR 链接，不夹带底层传输噪音"),
            "u7": ("验收与合并", "查看摘要和 PR，决定是否合并"),
            "u8": ("收尾清理", "`/t3-task-cleanup` 只清理本任务的工作树、临时分支和构建产物"),
            "u9": ("复盘与重试", "`/t3-insights` 看报告；不满意时用 `/t3-retry` 多模型重试"),
            "s5": ("工作流报告", "通信开销、胜率与漏检，用于调整模型推荐"),
        },
    },
    "en": {
        "eyebrow": "YOYO · BUSINESS FLOW",
        "title": "After installing Yoyo: one request, end to end",
        "subtitle": "Install, set models, start a task, run the stages, deliver and review. You talk only to the free main window; the background dispatcher launches and advances the work.",
        "desc": "Swimlane diagram of the Yoyo business flow after installation: you install and set models, start a task in the free main window and finish the interview and confirmation; the main window submits a contract command, the background dispatcher launches batches and orchestrates the Plan, Implement and CR & PR stages or the single-thread Direct/Standard lane; decision gates return to you or autonomous mode; after the delivery check the main window reports milestones, and you accept, merge, clean up and review.",
        "phases": ["Setup", "Start", "Clarify", "Dispatch", "Execute", "Deliver", "Review"],
        "lanes": [("You", "T3 Code chat"), ("Free main window", "branch-coordinator"), ("Background dispatcher", "branch-dispatcher"),
                  ("Execution agents", "stage skills / workers"), ("Local data", "panel · state · metrics")],
        "L_panel": "open panel, save", "L_writer": "sole writer", "L_metrics": "read local metrics",
        "legend": ["Your actions", "Main window", "Background dispatch", "Stage execution", "Local data", "Main flow", "Data or optional path", "Decision gate"],
        "note": "Each plugin's skills also run on their own without the coordinator, for example `/t3-cr-loop` on a feature branch or `/t3-tri-plan` in a project with `.trellis/`. With several coordinators, the optional `/t3-kerrigan` follows them all in one thread.",
        "nodes": {
            "u1": ("Install Yoyo", "Clone the repo, run `install-skills.sh` for all 3 plugins, get 15 OK lines from `--check`, then Restart agent session"),
            "u2": ("Set models", "Run `/t3-model-settings` and pick a model and effort for each role"),
            "s1": ("Model settings panel", "15 roles × 4 scopes (global / project / group / task) and named presets, loopback only"),
            "u3": ("Start a task", "Describe it to `/t3-branch-coordinator`, or hand off a finished design from another agent with `/t3-handoff`"),
            "c1": ("Project group", "Bootstrap or bind a group on the target branch with an immutable `groupScopeId`"),
            "d1": ("Start dispatcher", "A background thread paired 1:1 with the group receives its init pointer"),
            "c2": ("Interview", "Reads code and blast radius first, then asks one design-tree question per turn with a recommended answer"),
            "u4": ("Answer, decide", "Only product trade-offs and risks the code cannot answer"),
            "c3": ("Sign-off, tier", "Two models mock up UI only for real visual choices; picks Direct / Standard / Deep / Critical"),
            "u5": ("Confirmation", "Confirm scope, tier and authorization"),
            "c4": ("Contract command", "Sends only a persisted handoff pointer and never writes flow state itself"),
            "d2": ("Launch batch", "Sole writer of flow state; resolves the latest model settings per batch, then launches workers"),
            "s3": ("Flow state", "`t3-flow-v1`, group directory and selection receipts, locked in the Git common directory"),
            "d3": ("Orchestrate stages", "Checks each stage's receipt, worktree, HEAD and authorization, then advances silently.\n\nDuplicate messages have no effect. Missing evidence or a state change pauses the flow and keeps the raw evidence."),
            "w1": ("① Plan", "`/t3-tri-plan`: 3 blind designs → anonymous judge locks → design review → activation"),
            "c5": ("Decision gate", "Out-of-scope issues and high-risk choices come back to the main window"),
            "u6": ("Decide", "Or enable `/t3-autonomous-mode` to follow the recommendation with an audit trail"),
            "w2": ("② Implement", "`/t3-tdd-adversarial`: Blue implements and unit-tests ∥ Red writes independent integration tests, each red then green"),
            "w3": ("③ CR & PR", "`/t3-cr-loop`: multi-model first review → fix and recheck until converged → stop, merge or PR"),
            "w4": ("Direct / Standard", "One thread: short plan → implement → verify (Standard adds an independent review), replacing ①–③"),
            "s4": ("Local metrics", "Opt-in, off by default. Redacted records of handoffs, retries, reviewer contributions and usage."),
            "d4": ("Delivery check", "Clean HEAD, full tests on that SHA, review verdict, remote readback. Screens built from a design also need a visual Judge PASS or waiver"),
            "c6": ("Milestone report", "Structured summary and PR link, without transport noise"),
            "u7": ("Accept, merge", "Review the summary and PR, then decide whether to merge"),
            "u8": ("Wrap up", "`/t3-task-cleanup` removes only this task's worktrees, temp branches and build output"),
            "u9": ("Review, retry", "`/t3-insights` for reports; `/t3-retry` to rerun across models when unhappy"),
            "s5": ("Workflow report", "Overhead, win rates and misses that inform model recommendations"),
        },
    },
}

# ---------------------------------------------------------------- text metrics
CJK_PUNCT_NO_START = set("，。；：、）》」』！？,.;:)")


def is_wide(ch):
    o = ord(ch)
    return o >= 0x2E80 or ch in "①②③∥→×·–"


def char_w(ch, fs, mono):
    if is_wide(ch):
        return fs * (1.0 if ch not in "→×·–" else 0.75)
    if mono:
        return fs * 0.61
    if ch in "iljI.,:;|!'()[]/ ":
        return fs * 0.3
    if ch in "mwMW":
        return fs * 0.85
    if ch.isupper() or ch.isdigit():
        return fs * 0.64
    return fs * 0.53


def text_w(s, fs, mono=False):
    return sum(char_w(ch, fs, mono) for ch in s)


def units(paragraph):
    """Split a paragraph with `code` spans into breakable units: (text, mono)."""
    out = []
    for i, part in enumerate(re.split(r"`", paragraph)):
        if not part:
            continue
        if i % 2 == 1:
            out.append((part, True))
            continue
        for tok in re.findall(r"[A-Za-z0-9_\-./&:()'’]+ ?|\s|.", part):
            out.append((tok, False))
    return out


def wrap(paragraph, width, fs):
    lines, cur, cw = [], [], 0.0
    for txt, mono in units(paragraph):
        w = text_w(txt, fs, mono)
        if cur and cw + w > width and not (txt[0] in CJK_PUNCT_NO_START):
            lines.append(cur)
            cur, cw = [], 0.0
            if txt == " ":
                continue
        cur.append((txt, mono))
        cw += w
    if cur:
        lines.append(cur)
    # merge adjacent runs of same font
    merged = []
    for ln in lines:
        m = []
        for txt, mono in ln:
            if m and m[-1][1] == mono:
                m[-1] = (m[-1][0] + txt, mono)
            else:
                m.append((txt, mono))
        if m:
            m[-1] = (m[-1][0].rstrip(), m[-1][1])
        merged.append(m)
    return merged


def body_lines(body, width, fs=BODY_FS):
    out = []
    for para in body.split("\n"):
        out.extend(wrap(para, width, fs) if para else [[]])
    return out


def tspan_line(x, y, runs, fs, fill, cls_default="s"):
    parts = []
    for txt, mono in runs:
        if mono:
            parts.append(f'<tspan class="m" fill="{C["lime"]}" font-size="{fs - 1}">{escape(txt)}</tspan>')
        else:
            parts.append(f"<tspan>{escape(txt)}</tspan>")
    return f'<text x="{x:.1f}" y="{y:.1f}" class="{cls_default}" font-size="{fs}" fill="{fill}">{"".join(parts)}</text>'


# ---------------------------------------------------------------- build
def build(lang):
    T = TEXT[lang]
    col_x = {ln: MX + GUTTER + GAP + i * (COLW + GAP) for i, ln in enumerate(LANE_ORDER)}
    inner = COLW - 2 * PAD - 3 - 8

    # node content and natural heights
    nodes = {}
    for nid, lane, r0, r1, num, style in LAYOUT:
        title, body = T["nodes"][nid]
        tl_w = inner - (24 if num else 0) - (16 if style == "gate" else 0)
        tlines = wrap(title, tl_w, TITLE_FS)
        blines = body_lines(body, inner)
        h = PAD + len(tlines) * TITLE_H + 4 + len(blines) * LINE_H + PAD - 4
        nodes[nid] = dict(lane=lane, r0=r0, r1=r1, num=num, style=style, tlines=tlines, blines=blines, h=h)

    # row heights
    nrows = 15
    rh = {r: 0.0 for r in range(2, nrows)}
    for n in nodes.values():
        if n["r1"] - n["r0"] == 1:
            rh[n["r0"]] = max(rh[n["r0"]], n["h"])
    for n in nodes.values():
        span = list(range(n["r0"], n["r1"]))
        if len(span) > 1:
            total = sum(rh[r] for r in span) + ROW_GAP * (len(span) - 1)
            if n["h"] > total:
                rh[span[-1]] += n["h"] - total

    # header block
    y = 56
    head = []
    head.append(f'<text x="{MX}" y="{y}" class="m" font-size="13" fill="{C["lime"]}" font-weight="600" letter-spacing="2.4">{escape(T["eyebrow"])}</text>')
    y += 42
    head.append(f'<text x="{MX}" y="{y}" class="s" font-size="30" fill="{C["text"]}" font-weight="700">{escape(T["title"])}</text>')
    y += 30
    for ln in wrap(T["subtitle"], W - 2 * MX, 15):
        head.append(tspan_line(MX, y, ln, 15, C["muted"]))
        y += 22
    y += 18

    # lane header row
    lane_top = y
    lane_h = 46
    for i, ln in enumerate(LANE_ORDER):
        x = col_x[ln]
        name, sub = T["lanes"][i]
        head.append(f'<text x="{x:.1f}" y="{y + 16:.1f}" class="s" font-size="14.5" font-weight="700" fill="{C["text"]}">{escape(name)}</text>')
        head.append(f'<text x="{x:.1f}" y="{y + 34:.1f}" class="m" font-size="11" fill="{C["dim"]}">{escape(sub)}</text>')
        head.append(f'<rect x="{x:.1f}" y="{y + lane_h - 2:.1f}" width="{COLW:.1f}" height="2.5" rx="1.2" fill="{LANE[ln]}"/>')
    y = lane_top + lane_h + 26

    row_y = {}
    for r in range(2, nrows):
        row_y[r] = y
        y += rh[r] + ROW_GAP
    grid_bottom = y - ROW_GAP

    def rect(nid):
        n = nodes[nid]
        x = col_x[n["lane"]]
        t = row_y[n["r0"]]
        last = n["r1"] - 1
        b = row_y[last] + rh[last] if n["r1"] - n["r0"] > 1 else t + n["h"]
        return dict(l=x, r=x + COLW, t=t, b=b, cx=x + COLW / 2, cy=(t + b) / 2)

    body = []
    # phase bands + labels
    for i, (p0, p1) in enumerate(PHASES):
        top = row_y[p0] - 12
        bot = row_y[p1 - 1] + rh[p1 - 1] + 12
        if i % 2 == 0:
            body.append(f'<rect x="{MX - 8}" y="{top:.1f}" width="{W - 2 * MX + 16}" height="{bot - top:.1f}" rx="14" fill="{C["band"]}" opacity="0.85"/>')
        label = T["phases"][i]
        cx, cy = MX + GUTTER / 2 + 2, (top + bot) / 2
        if lang == "zh":
            n = len(label)
            step = 15
            y0 = cy - (n - 1) * step / 2 + 4
            for k, ch in enumerate(label):
                body.append(f'<text x="{cx:.1f}" y="{y0 + k * step:.1f}" class="s" font-size="12" font-weight="600" fill="{C["muted"]}" text-anchor="middle">{escape(ch)}</text>')
        else:
            body.append(f'<text x="{cx + 4:.1f}" y="{cy:.1f}" class="s" font-size="12" font-weight="600" fill="{C["muted"]}" text-anchor="middle" letter-spacing="1" transform="rotate(-90 {cx + 4:.1f} {cy:.1f})">{escape(label.upper())}</text>')

    # nodes
    for nid, n in nodes.items():
        R = rect(nid)
        col = LANE[n["lane"]]
        dash = ' stroke-dasharray="5 4"' if n["style"] in ("data", "alt") else ""
        fill = C["card"] if n["style"] != "data" else "#191a21"
        body.append(f'<rect x="{R["l"]:.1f}" y="{R["t"]:.1f}" width="{COLW:.1f}" height="{R["b"] - R["t"]:.1f}" rx="9" fill="{fill}" stroke="{C["stroke"]}"{dash}/>')
        if n["style"] == "alt":
            body.append(f'<line x1="{R["l"] + 1.5:.1f}" y1="{R["t"] + 6:.1f}" x2="{R["l"] + 1.5:.1f}" y2="{R["b"] - 6:.1f}" stroke="{col}" stroke-width="3" stroke-dasharray="5 4"/>')
        else:
            body.append(f'<rect x="{R["l"]:.1f}" y="{R["t"] + 6:.1f}" width="3" height="{R["b"] - R["t"] - 12:.1f}" rx="1.5" fill="{col}"/>')
        x = R["l"] + PAD + 3
        ty = R["t"] + PAD + 13
        tx = x
        if n["num"]:
            body.append(f'<circle cx="{x + 9:.1f}" cy="{ty - 4.5:.1f}" r="9" fill="{col}"/>')
            body.append(f'<text x="{x + 9:.1f}" y="{ty - 0.6:.1f}" class="s" font-size="10.5" font-weight="700" fill="{C["bg"]}" text-anchor="middle">{n["num"]}</text>')
            tx += 24
        if n["style"] == "gate":
            body.append(f'<path d="M{tx + 6:.1f},{ty - 11:.1f} L{tx + 12:.1f},{ty - 4.5:.1f} L{tx + 6:.1f},{ty + 2:.1f} L{tx:.1f},{ty - 4.5:.1f} Z" fill="{C["amber"]}"/>')
            tx += 18
        for k, ln in enumerate(n["tlines"]):
            body.append(tspan_line(tx, ty + k * TITLE_H, ln, TITLE_FS, C["text"]).replace('<text ', '<text font-weight="650" ', 1))
        by = ty + (len(n["tlines"]) - 1) * TITLE_H + 6 + LINE_H
        for k, ln in enumerate(n["blines"]):
            if ln:
                body.append(tspan_line(x, by + k * LINE_H, ln, BODY_FS, C["muted"]))

    # edges
    edges, labels = [], []
    for a, b, mode, o in EDGES:
        s, t = rect(a), rect(b)
        amber = bool(o.get("dash")) and (nodes[b]["lane"] == "s" or nodes[a]["lane"] == "s")
        color = C["amber"] if amber else C["edge"]
        marker = "ar-amber" if amber else "ar-grey"
        if mode == "h":
            top, bot = max(s["t"], t["t"]), min(s["b"], t["b"])
            yy = (top + bot) / 2 if top < bot else t["cy"]
            yy += o.get("dy", 0)
            right = t["l"] > s["r"]
            x1 = s["r"] if right else s["l"]
            x2 = t["l"] - 1 if right else t["r"] + 1
            if o.get("both"):
                x1 += 1 if right else -1
            d = f"M{x1:.1f},{yy:.1f} H{x2:.1f}"
            lx, ly = (x1 + x2) / 2, yy - 6
        elif mode == "v":
            lft, rgt = max(s["l"], t["l"]), min(s["r"], t["r"])
            xx = (lft + rgt) / 2 if lft < rgt else t["cx"]
            down = t["t"] > s["b"]
            d = f'M{xx:.1f},{s["b"] if down else s["t"]:.1f} V{(t["t"] - 1) if down else (t["b"] + 1):.1f}'
            lx, ly = xx, (s["b"] + t["t"]) / 2
        else:
            yy = s["cy"] + o.get("dy", 0)
            right = t["cx"] > s["r"]
            x1, x2 = (s["r"] if right else s["l"]), t["cx"]
            down = t["t"] > yy
            y2 = t["t"] - 1 if down else t["b"] + 1
            rad, sx, sy = 10, (1 if right else -1), (1 if down else -1)
            d = f"M{x1:.1f},{yy:.1f} H{x2 - sx * rad:.1f} Q{x2:.1f},{yy:.1f} {x2:.1f},{yy + sy * rad:.1f} V{y2:.1f}"
            lx, ly = (x1 + x2) / 2, yy - 6
        extra = ' stroke-dasharray="5 4"' if o.get("dash") else ""
        ms = f' marker-start="url(#{marker})"' if o.get("both") else ""
        edges.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.7"{extra} marker-end="url(#{marker})"{ms}/>')
        if o.get("label"):
            lab = T[o["label"]]
            w = text_w(lab, 11) + 12
            labels.append(f'<rect x="{lx - w / 2:.1f}" y="{ly - 12:.1f}" width="{w:.1f}" height="17" rx="5" fill="{C["bg"]}"/>')
            labels.append(f'<text x="{lx:.1f}" y="{ly + 0.5:.1f}" class="s" font-size="11" fill="{color}" text-anchor="middle">{escape(lab)}</text>')

    # legend
    y = grid_bottom + 48
    foot = [f'<line x1="{MX}" y1="{y - 20}" x2="{W - MX}" y2="{y - 16}" stroke="{C["stroke"]}"/>']
    x = MX
    leg = T["legend"]
    items = [("sw", LANE[k]) for k in LANE_ORDER] + [("solid", C["edge"]), ("dash", C["amber"]), ("gate", C["amber"])]
    for (kind, col), name in zip(items, leg):
        if kind == "sw":
            foot.append(f'<rect x="{x}" y="{y - 9}" width="11" height="11" rx="2.5" fill="{col}"/>')
            x += 18
        elif kind == "gate":
            foot.append(f'<path d="M{x + 6},{y - 10} L{x + 12},{y - 3.5} L{x + 6},{y + 3} L{x},{y - 3.5} Z" fill="{col}"/>')
            x += 19
        else:
            da = ' stroke-dasharray="5 4"' if kind == "dash" else ""
            foot.append(f'<line x1="{x}" y1="{y - 3.5}" x2="{x + 26}" y2="{y - 3.5}" stroke="{col}" stroke-width="1.7"{da}/>')
            x += 33
        foot.append(f'<text x="{x}" y="{y + 1}" class="s" font-size="12" fill="{C["muted"]}">{escape(name)}</text>')
        x += text_w(name, 12) + 24
    y += 30
    for ln in wrap(T["note"], W - 2 * MX, 12.5):
        foot.append(tspan_line(MX, y, ln, 12.5, C["dim"]))
        y += 19
    H = int(y + 26)

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" aria-labelledby="flow-title flow-desc">',
        '<!-- Generated by docs/images/tools/gen_business_flow_svg.py; edit the script, not this file. -->',
        f'<title id="flow-title">{escape(T["title"])}</title>',
        f'<desc id="flow-desc">{escape(T["desc"])}</desc>',
        f'<style>.s{{font-family:{SANS}}}.m{{font-family:{MONO}}}</style>',
        '<defs>',
        f'<pattern id="grid" width="16" height="16" patternUnits="userSpaceOnUse"><circle cx="8" cy="8" r="1.05" fill="#2a2c34"/></pattern>',
        f'<radialGradient id="glow" cx="0.85" cy="0.05" r="0.6"><stop offset="0" stop-color="{C["lime"]}" stop-opacity="0.06"/><stop offset="1" stop-color="{C["lime"]}" stop-opacity="0"/></radialGradient>',
        f'<marker id="ar-grey" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse" markerUnits="userSpaceOnUse"><path d="M0,0 L10,5 L0,10 L2.6,5 Z" fill="{C["edge"]}"/></marker>',
        f'<marker id="ar-amber" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse" markerUnits="userSpaceOnUse"><path d="M0,0 L10,5 L0,10 L2.6,5 Z" fill="{C["amber"]}"/></marker>',
        '</defs>',
        f'<rect x="0.5" y="0.5" width="{W - 1}" height="{H - 1}" rx="26" fill="{C["bg"]}" stroke="{C["stroke"]}"/>',
        f'<rect x="0.5" y="0.5" width="{W - 1}" height="{H - 1}" rx="26" fill="url(#grid)"/>',
        f'<rect x="0.5" y="0.5" width="{W - 1}" height="{H - 1}" rx="26" fill="url(#glow)"/>',
        *head, *body, *edges, *labels, *foot,
        '</svg>',
    ]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    out_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    for lang, name in (("zh", "yoyo-business-flow.svg"), ("en", "yoyo-business-flow-en.svg")):
        with open(f"{out_dir}/{name}", "w", encoding="utf-8") as f:
            f.write(build(lang))
        print("wrote", name)
