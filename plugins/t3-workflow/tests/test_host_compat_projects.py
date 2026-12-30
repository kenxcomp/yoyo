"""Project selection and identity backfill through the workflow entry points."""
import json
import subprocess

from cross_repo_support import CLI, LINKED, PROJECT_B, SHAPES, CrossRepoFixture
from host_compat_support import STAMP, SampleChecks, compact_project, compact_projects
from kerrigan_support import SCRATCH, WORDING, numbered
from native_bridge_support import BridgeCase
from peer_inquiry_support import PeerFixture
from test_kerrigan_requests import RequestFixture


class ProjectInputs(CrossRepoFixture):
    def options(self, chain, *choice, linked=False):
        if not linked:
            return ["--projects", self.saved(chain), *choice]
        links = dict(SHAPES["environmentLinks"], links=[{"environmentId": LINKED}])
        return ["--projects", self.saved(self.listing([])), "--environment-links", self.saved(links),
                "--linked-projects", f"{LINKED}={self.saved(chain)}",
                *(("--environment", LINKED) if choice[0] == "--path" else ()), *choice]

    def rejected(self, chain, phrase, *, linked=False):
        args = self.options(chain, "--project", PROJECT_B, linked=linked)
        result = subprocess.run(list(map(str, ["python3", "-B", CLI, "resolve", *args])),
                                cwd=self.repo, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertIn("--linked-projects" if linked else "--projects", result.stderr)
        self.assertIn(phrase, result.stderr)


class ProjectListings(SampleChecks, ProjectInputs):
    def test_compact_pages_select_like_full_pages(self):
        self.coordinator()
        for linked in (False, True):
            path = "/srv/sample/repo-b" if linked else str(self.other)
            first, target = self.rows()
            target = dict(target, workspaceRoot=path)
            for chain in (self.listing([first, target]), self.listing([first], [target])):
                for command in ("resolve", "discover"):
                    for option, value in (("--project", PROJECT_B), ("--path", path), ("--name", "Repo B")):
                        with self.subTest(linked=linked, pages=len(chain), command=command, option=option):
                            reads = self.read() if command == "discover" and not linked else []
                            full = self.cross(command, *self.options(chain, option, value, linked=linked), *reads)
                            expected = ("ambiguous" if option == "--name" else "remote_only" if linked
                                        else "one" if command == "discover" else "local")
                            self.assertEqual(full.get("outcome"), expected, full)
                            compact = self.options(compact_projects(chain), option, value, linked=linked)
                            self.assertEqual(self.cross(command, *compact, *reads), full)

    def test_archived_and_deleted_projects_are_left_out(self):
        for field in ("archivedAt", "deletedAt"):
            for compact in (False, True):
                with self.subTest(field=field, compact=compact):
                    row = self.rows()[1]
                    row = compact_project(row) if compact else row
                    row[field] = STAMP
                    answer = self.cross("resolve", *self.options(self.listing([row]), "--project", PROJECT_B))
                    self.assertEqual(answer.get("outcome"), "not_registered", answer)

    def test_malformed_rows_are_refused(self):
        row = self.rows()[1]
        for field, value in (("id", []), ("title", None), ("workspaceRoot", 1), ("archivedAt", False),
                             ("deletedAt", 0), ("repositoryIdentity", "bad")):
            with self.subTest(field=field):
                self.rejected(self.listing([dict(row, **{field: value})]), "invalid project row")
        chain = self.listing([row])
        del chain[0]["page"]["nextCursor"]
        self.rejected(chain, "invalid project page")
        self.rejected(self.listing([row], [dict(row, title="Another title")]), "two different rows for project")


class ProjectNames(ProjectInputs):
    def repository(self, url="git@example.invalid:team/repo.git", key="example.invalid/team/repo",
                   name="repo", path="team/repo"):
        row = self.rows()[1]
        return dict(row, repositoryIdentity={
            "canonicalKey": key, "locator": {"remoteUrl": url}, "name": name, "displayName": path,
        })

    def lookup(self, chain, name, *, command="resolve", linked=False):
        return self.cross(command, *self.options(chain, "--name", name, linked=linked))

    def needs_reads(self, answer, projects, linked):
        self.assertEqual(answer.get("outcome"), "evidence_required", answer)
        self.assertNotIn("candidates", answer)
        self.assertCountEqual(list(zip(answer["calls"], answer["missing"], strict=True)), [
            ({"tool": "t3_project_read", "args": {
                "projectId": project, **({"environmentId": LINKED} if linked else {})}},
             {"projectId": project, "reason": "full_identity"}) for project in projects
        ])

    def candidates(self, answer, *projects):
        self.assertEqual(answer.get("outcome"), "ambiguous", answer)
        self.assertCountEqual([row["projectId"] for row in answer["candidates"]], projects)

    def test_a_canonical_key_gives_its_repository_names(self):
        for path, name in (("Team/Repo", "Repo"), ("team/subgroup/repo", "repo"), ("team/repo.git", "repo.git")):
            key = f"example.invalid/{path}"
            full = self.listing([self.repository(key=key, name=name, path=path)])
            for alias in (path, name.swapcase(), key):
                with self.subTest(path=path, alias=alias):
                    expected = self.lookup(full, alias)
                    self.candidates(expected, PROJECT_B)
                    self.assertEqual(self.lookup(compact_projects(full), alias), expected)

    def test_a_url_name_asks_for_the_project_and_then_matches(self):
        for url in ("git@example.invalid:team/repo.git", "/srv/sample/repo", "./repo.git", "~/sample/repo"):
            row = self.repository(url)
            full = self.listing([row])
            for linked in (False, True):
                with self.subTest(url=url, linked=linked):
                    expected = self.lookup(full, url, linked=linked)
                    self.candidates(expected, PROJECT_B)
                    compact = compact_projects(full)
                    self.needs_reads(self.lookup(compact, url, linked=linked), [PROJECT_B], linked)
                    self.assertEqual(self.lookup([*compact, {"read": row}], url, linked=linked), expected)

    def title_collision(self, name, row, command, linked):
        competing = dict(self.rows()[0], title=name)
        full = self.listing([competing], [row])
        expected = self.lookup(full, name, command=command, linked=linked)
        self.candidates(expected, competing["id"], PROJECT_B)
        compact = compact_projects(full)
        self.needs_reads(self.lookup(compact, name, command=command, linked=linked), [PROJECT_B], linked)
        self.assertEqual(self.lookup([{"read": row}, *compact], name, command=command, linked=linked), expected)

    def test_a_matching_title_waits_for_every_open_candidate(self):
        for linked in (False, True):
            for command in ("resolve", "discover"):
                with self.subTest(linked=linked, command=command):
                    url = "git@example.invalid:team/repo.git"
                    self.title_collision(url, self.repository(url), command, linked)

    def test_an_escaped_name_asks_beside_a_matching_title(self):
        for linked in (False, True):
            for command in ("resolve", "discover"):
                with self.subTest(linked=linked, command=command):
                    self.title_collision("%72epo", self.repository(name="%72epo", path="team/%72epo"),
                                         command, linked)

    def test_a_key_without_a_hosted_form_asks(self):
        for key in ("local:sample", "example.invalid/repo", "example.invalid/team/%72epo"):
            with self.subTest(key=key):
                row = self.repository(key=key)
                compact = compact_projects(self.listing([row]))
                self.needs_reads(self.lookup(compact, "repo"), [PROJECT_B], False)
                self.candidates(self.lookup([*compact, {"read": row}], "repo"), PROJECT_B)
                self.candidates(self.lookup(compact, key), PROJECT_B)

    def test_a_read_without_an_identity_changes_nothing(self):
        url = "git@example.invalid:team/repo.git"
        row = self.repository(url)
        full = self.listing([dict(self.rows()[0], title=url), row])
        compact = compact_projects(full)
        key = row["repositoryIdentity"]["canonicalKey"]
        unusable = (None, {"canonicalKey": key}, {"canonicalKey": key, "locator": {"remoteUrl": " "}})
        for linked in (False, True):
            for command in ("resolve", "discover"):
                for identity in unusable:
                    with self.subTest(linked=linked, command=command, identity=identity):
                        chain = [*compact, {"read": dict(row, repositoryIdentity=identity)}]
                        self.needs_reads(self.lookup(chain, url, command=command, linked=linked), [PROJECT_B], linked)
                        expected = self.lookup(full, url, command=command, linked=linked)
                        actual = self.lookup([*chain, {"read": row}], url, command=command, linked=linked)
                        self.assertEqual(actual, expected)

    def test_a_contradicting_read_is_refused(self):
        row = self.repository()
        for change, phrase in (({"id": "absent"}, "is not in the listing"),
                               ({"title": "Other"}, "two different rows for project ID"),
                               ({"workspaceRoot": "/tmp/other"}, "two different rows for project ID"),
                               ({"archivedAt": STAMP}, "two different rows for project ID"),
                               ({"repositoryIdentity": {"canonicalKey": "other"}}, "two different rows for project ID"),
                               ({"id": None}, "invalid project row")):
            for linked in (False, True):
                with self.subTest(change=change, linked=linked):
                    compact = compact_projects(self.listing([row]))
                    self.rejected([*compact, {"read": dict(row, **change)}], phrase, linked=linked)

    def test_an_unknown_plain_name_ends_at_once(self):
        full = self.listing([self.repository()])
        for linked in (False, True):
            for command in ("resolve", "discover"):
                with self.subTest(linked=linked, command=command):
                    expected = self.lookup(full, "unknown", command=command, linked=linked)
                    self.assertEqual(expected.get("outcome"), "not_registered", expected)
                    self.assertEqual(self.lookup(compact_projects(full), "unknown", command=command, linked=linked),
                                     expected)

    def test_full_listings_never_ask(self):
        row = self.repository()
        for name in (row["repositoryIdentity"]["locator"]["remoteUrl"], row["title"], "repo"):
            with self.subTest(name=name):
                self.candidates(self.lookup(self.listing([row]), name), PROJECT_B)


class KerriganProjects(RequestFixture):
    def test_a_hub_starts_from_a_compact_listing(self):
        for archived in (False, True):
            for compact in (False, True):
                with self.subTest(archived=archived, compact=compact):
                    self.state_file.unlink(missing_ok=True)
                    row = self.project(SCRATCH, self.scratch, archivedAt=STAMP if archived else None)
                    chain = self.listing([row])
                    projects = self.saved(compact_projects(chain) if compact else chain)
                    answer = self.start(projects=projects)
                    self.assertEqual(answer["registration"]["threadId"], self.hub_args()[1])

    def test_a_request_stays_open_until_its_project_is_known(self):
        self.start()
        url = "git@example.invalid:team/repo.git"
        for linked in (False, True):
            with self.subTest(linked=linked):
                row = dict(self.rows()[1], repositoryIdentity={
                    "canonicalKey": "example.invalid/team/repo", "locator": {"remoteUrl": url},
                })
                competing = dict(self.rows()[0], title=url, id="competing")
                chain = self.listing([competing], [row])
                compact = compact_projects(chain)
                proof = self.proof([(10 + linked, "human", f"{WORDING} {linked}")], active=10 + linked)
                path = self.saved(compact)
                if linked:
                    links = self.saved(dict(SHAPES["environmentLinks"], links=[{"environmentId": LINKED}]))
                    options = ("--projects", self.saved(self.listing([])), "--environment-links", links,
                               "--linked-projects", f"{LINKED}={path}")
                else:
                    options = ("--projects", path)
                args = ("request", *self.hub_args(), *proof, *options, "--name", url)
                first = self.hub("evidence_required", *args)
                self.assertNotIn("hostCall", first)
                self.assertIsNone(first.get("batch"))
                self.assertNotIn("candidates", first)
                expected_args = {"projectId": PROJECT_B, **({"environmentId": LINKED} if linked else {})}
                self.assertEqual(first["calls"], [{"tool": "t3_project_read", "args": expected_args}])
                self.assertEqual(first["missing"], [{"projectId": PROJECT_B, "reason": "full_identity"}])
                stalled = [*compact, {"read": dict(row, repositoryIdentity=None)}]
                path.write_text(json.dumps(stalled))
                self.assertEqual(self.hub("evidence_required", *args), first)
                request = next(entry for entry in json.loads(self.state_file.read_text())["requests"]
                               if str(entry["number"]) == str(numbered(first["label"])))
                self.assertEqual([quote["text"] for quote in request["quotes"]], [f"{WORDING} {linked}"])
                self.assertIsNone(request["endedAt"])
                self.assertIsNone(request["call"])
                path.write_text(json.dumps([*stalled, {"read": row}]))
                choice = self.hub("ambiguous", *args)
                self.assertEqual(choice.get("label"), first["label"])
                for project in chain[0]["page"]["projects"] + chain[1]["page"]["projects"]:
                    self.assertIn(project["workspaceRoot"], choice["text"])
                path.write_text(json.dumps(chain))
                self.assertEqual(self.hub("ambiguous", *args), choice)

    def test_an_unknown_name_still_ends_the_request(self):
        self.start()
        answer = self.request("not_registered", choice=("--name", "unknown"))
        self.assertNotIn("hostCall", answer)
        record, = json.loads(self.state_file.read_text())["requests"]
        self.assertEqual(record.get("reason"), "not_registered", record)
        self.assertEqual(record.get("state"), "closed", record)
        self.assertIsNotNone(record.get("endedAt"), record)


class InquiryProjects(PeerFixture):
    def test_discovery_accepts_compact_projects(self):
        self.target()
        args = ("--target-project", PROJECT_B, *self.read())
        full = self.listing(self.rows()[:1], self.rows()[1:])
        expected = self.discover("one", *args, projects=self.saved(full))
        self.assertEqual(self.discover("one", *args, projects=self.saved(compact_projects(full))), expected)


class BridgeProjects(BridgeCase):
    def test_registration_accepts_compact_projects(self):
        repo = self.repo()
        self.start_bridge()
        self.pair()
        row = dict(id="sample-project", title="Sample", workspaceRoot=str(repo), archivedAt=None, deletedAt=None)
        results = []
        for compact in (False, True):
            with self.subTest(compact=compact):
                answer = self.control("context.register", projectPages=[
                    {"requestedCursor": None, "page": {"projects": [compact_project(row) if compact else row],
                                                       "nextCursor": None}},
                ])
                self.assertIs(answer.get("ok"), True, answer)
                results.append(self.get("contexts")["data"]["repositories"])
        self.assertTrue(results)
        self.assertTrue(any(checkout["projects"] for repo in results[0] for checkout in repo["checkouts"]))
        if len(results) == 2:
            self.assertEqual(*results)
