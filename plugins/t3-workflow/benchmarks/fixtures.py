"""Pinned synthetic workload and historical message rendering."""
from dataclasses import dataclass
import re

from roles import compact, original


BASE = "a" * 40
PLAN = "b" * 40
IMPLEMENTED = "c" * 40
FINAL = "d" * 40
COMMAND = "python3 -m unittest test_view"
CHECKS = [COMMAND + " View.empty", "clean HEAD, final build + lint", "retain build output"]
MODEL = dict(provider="codex", model="demo", effortKey="reasoningEffort", effort="high")
SELECTION = dict(instanceId=MODEL["provider"], model=MODEL["model"],
                 options={MODEL["effortKey"]: MODEL["effort"]})


@dataclass(frozen=True)
class Case:
    name: str
    trellis: bool = False
    publish: bool = False
    ui: bool = False
    pause: bool = False
    direct: bool = False
    recover: bool = False
    starts_at: int = 0

    @property
    def tier(self):
        return "ui-light" if self.ui else "high-risk"

    def launch(self):
        config = dict(HOST=MODEL, _routing=dict(version=1, project="1" * 64,
                                               thread="C1", task=self.name, pins={}))
        goal = "为空标题展示占位文案，保留已有非空标题及存储格式。"
        meta = dict(taskTitle="空标题提示", targetBranch="main", baseRef="main",
                    expectedBaseSha=BASE, hasTrellis=self.trellis,
                    workflowTier="small-direct" if self.direct else ("tdd" if self.trellis else "single-track"),
                    implementationAuthorized=not self.pause, publishAuthorized=self.publish,
                    coordinatorThreadId="C1", modelConfig=config,
                    completionEvidence=CHECKS, testCommand=COMMAND, expectedTestIds=["View.empty"],
                    tddExemptReason="" if self.trellis else "copy-only",
                    uiMockupRef="/fixture/demo/mock.html" if self.ui else "",
                    uiConstraints="UI_SIGN_OFF=completed, preserve contrast" if self.ui else "")
        return dict(goal=goal, branch="feat/demo", workspace="worktree", dirty="clean", meta=meta)

    def state(self, stage):
        launch = self.launch()
        meta = dict(launch["meta"], taskThreadId="W1", implementationAuthorized=True,
                    planCommitSha=PLAN, taskDir=".trellis/tasks/demo" if self.trellis else "",
                    planDocRef="" if self.trellis else "design.md")
        calibration = dict(status="pending", crFocusNotes=[], changedFiles=[], keyContracts=[],
                           taskDir=meta["taskDir"], planDocRef=meta["planDocRef"], planCommitSha=PLAN,
                           implementedSha="", calibratedAt="", testCommand=COMMAND, verifiedTests="",
                           expectedTestIds=["View.empty"], redToGreenEvidence="", alignmentSummary="",
                           minorAdjustments=[])
        if stage == 3:
            calibration.update(status="passed", implementedSha=IMPLEMENTED, changedFiles=["view.txt"],
                               verifiedTests="View.empty PASS", crFocusNotes=["preserve existing titles"])
        return dict(schemaVersion=1, worktreeRoot="/fixture/demo", gitCommonDir="/fixture/demo/.git",
                    taskBranch=launch["branch"], stage="stage1-planning" if stage == 2 else "stage2-calibrated",
                    createdAt="2025-01-01T12:00:00Z", updatedAt="2025-01-01T12:10:00Z", taskMeta=meta,
                    ownership=dict(allDelegates=[], replaySlots=[], simulators=[],
                                   buildOutputs=[dict(path="/fixture/build", kind="test-output", disposition="active")]),
                    mergeState=dict(contractSha="e" * 40, preMergeHead="", postRedHead="", postBlueHead="",
                                    postRedHeadStatus="unset", postBlueHeadStatus="unset", lastVerifiedStage="unset",
                                    lastRedInputTree="", lastRedInputPaths=[], activeMergeIntent=None),
                    planCalibration=calibration,
                    crState=dict(reviewedBaseSha="", lastReviewedHead="", verifiedSha="", prUrl="", publishStatus="unset"))

    def completed(self, pr):
        workflow = self.state(2 if self.direct else 3)
        workflow["stage"] = "completed"
        if self.direct:
            workflow["taskMeta"].update(planDocRef="", planCommitSha="")
        else:
            workflow["planCalibration"].update(implementedSha=FINAL,
                                               redToGreenEvidence="View.empty RED/GREEN" if self.trellis else "")
            workflow["crState"].update(reviewedBaseSha=BASE, lastReviewedHead=FINAL)
        workflow["crState"].update(verifiedSha=FINAL, prUrl=pr["url"] if pr else "",
                                   publishStatus="published" if pr else "local-only")
        return workflow


CASES = [Case("A", direct=True)] + [
    Case(label + suffix, trellis=label == "C", publish=pr, ui=ui)
    for label in ("B", "C")
    for suffix, pr, ui in [("-local", False, False), ("-pr", True, False), ("-ui", True, True)]
] + [Case("D", pause=True), Case("E1", recover=True), Case("E2", direct=True, starts_at=15)]


def templates():
    text = original("t3-workflow/references/coordinator-templates.md")
    return re.findall(r"^```markdown\n(.*?)\n```", text, re.MULTILINE | re.DOTALL)[:3]


def fill(template, case):
    launch = case.launch()
    meta = launch["meta"]
    ui = (meta["uiMockupRef"] + " " + meta["uiConstraints"]).strip()
    publication = "PR into main" if case.publish else "本地收敛"
    substitutions = {
        "目标、背景、已确认需求决策与明确 Non-goals；若含 UI 改动附拍板约束与 HTML 设计稿路径/正文": launch["goal"] + ui,
        "已授权直接实施 / 仅规划至审批暂停": "仅规划至审批暂停" if case.pause else "已授权直接实施",
        "已授权验证后提 PR（base=<TARGET_BRANCH>） / 仅本地收敛不推送": publication,
        "HOST 批次返回的 modelConfig，含 _routing": compact(meta["modelConfig"]),
        "TARGET_BRANCH": "main", "BASE_REF": "main", "EXPECTED_BASE_SHA": BASE,
        "worktree | root: PATH | existing_worktree: PATH": "worktree", "task-branch": launch["branch"],
        "clean | 清单及隔离规则": "clean", "测试命令、预期用例 ID 与结果": CHECKS[0],
        "TDD 逐 ID 红绿证明": "View.empty RED/GREEN" if case.trellis else "豁免",
        "真实运行证据": "运行日志", "构建/lint/PR base+head SHA": CHECKS[1],
        "待清理资源清单": CHECKS[2], "逐条列出": compact(CHECKS), "PLAN_COMMIT_SHA": PLAN,
        "IMPLEMENTED_SHA": IMPLEMENTED, "PR into TARGET_BRANCH / 本地收敛": publication,
        "PR/本地": publication, "COORDINATOR_THREAD_ID": "C1", "路径/约束或无": ui or "无",
        "task": "demo", "high-risk|standard|ui-light": case.tier, "high-risk|ui-light": case.tier,
    }
    for tag, value in substitutions.items():
        template = template.replace("<" + tag + ">", value)
    # Give the historical path the benefit of trimming non-applicable B1 branches.
    if case.direct:
        template = re.sub(r"- <中大型.*?(?=- <小型)", "", template, flags=re.DOTALL)
    else:
        template = re.sub(r"- <小型.*?(?=### PR)", "", template, flags=re.DOTALL)
    if not case.publish:
        template = re.sub(r"### PR 推送.*?(?=## 工作区)", "", template, flags=re.DOTALL)
    return re.sub(r"^- <(.*?)>$", r"- \1", template, flags=re.MULTILINE)
