import hashlib
import json
import sqlite3
import tempfile
import unittest
from dataclasses import FrozenInstanceError, asdict, replace
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch

from forgemind.bootstrap import build_controller
from forgemind.core.models import (
    MAX_TEXT_BYTES,
    ExecutionPolicy, ExpertSpec, FrozenExpert, ManagedGraphLimits, NodeSchedule,
    RunReport, SchedulingSnapshot, Task, TaskStatus, canonical_json, json_digest,
)
from forgemind.runtime import ExpertRegistry
from forgemind.runtime.registry import FrozenRegistry
from forgemind.scheduler import Scheduler


class Phase7ValueTests(unittest.TestCase):
    def test_unicode_profiles_have_stable_digest_and_dispatch_local_registry(self):
        live = ExpertRegistry([
            ExpertSpec("worker", "工人", ["设计", "🧪"], "系统提示雪", "模型α"),
            ExpertSpec("other", "Other", ["audit"]),
            ExpertSpec("reviewer", "审查", [], "审查提示", "模型β"),
        ])
        profiles = live.freeze()
        frozen = FrozenRegistry(profiles, "worker")
        self.assertEqual(live.route("audit").id, "other")
        # Routing during dispatch deliberately resolves the persisted plan,
        # rather than making another keyword-based choice.
        self.assertEqual(frozen.route("audit").id, "worker")
        for expert in live.all():
            self.assertEqual(frozen.get(expert.id), expert)
        self.assertEqual(frozen.reviewer(), live.reviewer())
        copy = frozen.get("worker")
        copy.capabilities.append("changed")
        copy.system_prompt = "changed"
        self.assertEqual(frozen.get("worker"), live.get("worker"))
        encoded = canonical_json([asdict(p) for p in profiles])
        loaded = tuple(FrozenExpert(**p) for p in json.loads(encoded))
        self.assertEqual(loaded, profiles)
        for profile in loaded:
            self.assertEqual(profile.profile_digest, hashlib.sha256(profile.canonical_json().encode("utf-8")).hexdigest())
        with self.assertRaises(KeyError):
            frozen.get("missing")
        for invalid, planned in ((profiles[:-1], "worker"), (profiles, "missing"),
                                 (profiles, "reviewer"), (profiles + profiles[:1], "worker")):
            with self.subTest(planned=planned), self.assertRaises(ValueError):
                FrozenRegistry(invalid, planned)

    def test_frozen_expert_detaches_spec_and_capabilities_and_recomputes_digest(self):
        capabilities = ["code", "test"]
        expert = ExpertSpec("worker", "Worker", capabilities, "原提示", "model-a")
        frozen = FrozenExpert.from_spec(expert)
        direct = FrozenExpert("worker", "Worker", capabilities, "原提示", "model-a")
        original = frozen.canonical_json()
        capabilities.append("mutated")
        expert.id = "changed"
        expert.model = "model-b"
        expert.system_prompt = "different"
        self.assertEqual(frozen, direct)
        self.assertEqual(frozen.capabilities, ("code", "test"))
        self.assertEqual(frozen.canonical_json(), original)
        expected = json.dumps(
            dict(id="worker", role="Worker", capabilities=["code", "test"],
                 system_prompt="原提示", model="model-a", gateway_pool="default"),
            sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
        )
        self.assertEqual(original, expected)
        self.assertEqual(frozen.profile_digest, hashlib.sha256(expected.encode()).hexdigest())
        self.assertEqual(FrozenExpert(**asdict(frozen)), frozen)
        with self.assertRaisesRegex(ValueError, "digest"):
            replace(frozen, model="tampered")
        with self.assertRaises(FrozenInstanceError):
            frozen.model = "bad"
        copy = frozen.to_spec()
        copy.capabilities.append("new")
        self.assertEqual(frozen.capabilities, ("code", "test"))

    def test_profile_rejects_invalid_text_and_mutable_nested_values(self):
        profile = FrozenExpert.from_spec(ExpertSpec("w", "Worker"))
        for field in ("id", "role", "model", "gateway_pool"):
            for bad in ("", " ", "a\x00b", "\ud800", [], True):
                with self.subTest(field=field, bad=repr(bad)), self.assertRaises(ValueError):
                    replace(profile, **{field: bad, "profile_digest": ""})
        for bad in ({"x"}, {"x": 1}, [[], "x"], ("\udfff",), "code"):
            with self.subTest(capabilities=repr(bad)), self.assertRaises(ValueError):
                replace(profile, capabilities=bad, profile_digest="")

    def test_limits_default_and_zero_context_semantics(self):
        limits = ManagedGraphLimits()
        self.assertEqual(asdict(limits), dict(nodes=10000, edges=50000,
            private_bytes=64 * 1024**2, dependency_bytes=8 * 1024**2,
            name_bytes=128, context_parents=16))
        self.assertEqual(ManagedGraphLimits(context_parents=0).context_parents, 0)
        with self.assertRaises(FrozenInstanceError):
            limits.nodes = 1
        for field in asdict(limits):
            for bad in (True, False, -1, 1.5, "1", [], float("inf"), 2**63):
                with self.subTest(field=field, bad=repr(bad)), self.assertRaises(ValueError):
                    replace(limits, **{field: bad})
            if field != "context_parents":
                with self.subTest(field=field), self.assertRaises(ValueError):
                    replace(limits, **{field: 0})

    def test_policy_validation_and_canonical_roundtrip(self):
        policy = ExecutionPolicy(budget_scope="预算", resource_policy_id="r", context_policy_id="c")
        self.assertEqual(ExecutionPolicy.from_json(policy.canonical_json()), policy)
        self.assertEqual(policy.policy_digest, hashlib.sha256(policy.canonical_json().encode()).hexdigest())
        for field, bad in (
            ("mode", "fifo_v2"), ("mode", []), ("strict_shared", True),
            ("strict_shared", 1), ("limits", {}), ("limits", []),
        ):
            with self.subTest(field=field, bad=repr(bad)), self.assertRaises(ValueError):
                replace(policy, **{field: bad})
        with self.assertRaisesRegex(ValueError, "not implemented"):
            ExecutionPolicy(strict_shared=True)
        for bad in (True, False, 0, -1, float("nan"), float("inf"), -float("inf"), 10**400, [], "30"):
            with self.subTest(ttl=repr(bad)), self.assertRaises(ValueError):
                ExecutionPolicy(lease_ttl=bad)
        for field in ("budget_scope", "resource_policy_id", "context_policy_id"):
            for bad in ("", " ", "a\x00b", "\ud800", [], 1):
                with self.subTest(field=field, bad=repr(bad)), self.assertRaises(ValueError):
                    ExecutionPolicy(**{field: bad})

    def test_schedule_and_reports_are_validated_and_immutable(self):
        node = NodeSchedule("g", "n", "worker", None)
        for field in ("ready_seq", "generation", "next_call_seq"):
            for bad in (True, -1, 1.2, float("inf"), [], 2**63):
                with self.subTest(field=field), self.assertRaises(ValueError):
                    replace(node, **{field: bad})
        for field in ("graph_id", "name", "planned_expert_id", "wait_reason"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                replace(node, **{field: []})
        backing = {"n": "retry"}
        tasks = {"n": Task("snapshot")}
        report = RunReport(MappingProxyType(tasks), MappingProxyType(backing), 100.0)
        task = tasks.pop("n")
        self.assertEqual(report.tasks, {"n": task})
        with self.assertRaises(TypeError):
            report.tasks["n"] = task
        with self.assertRaises(FrozenInstanceError):
            report.tasks = MappingProxyType({})
        backing["n"] = "changed"
        self.assertEqual(report.blocked["n"], "retry")
        with self.assertRaises(TypeError):
            report.blocked["n"] = "bad"
        snapshot = SchedulingSnapshot("g", "fifo_v1", 2, 1, 1, 4)
        for factory in (lambda: RunReport(tasks=True), lambda: RunReport(tasks=1),
                        lambda: RunReport(tasks=[]), lambda: RunReport(tasks={}),
                        lambda: RunReport(tasks=MappingProxyType({"n": 1})),
                        lambda: RunReport(tasks=MappingProxyType({" ": task})),
                        lambda: RunReport(blocked={}),
                        lambda: RunReport(next_wake_at=float("nan")),
                        lambda: replace(snapshot, ready_count=True),
                        lambda: replace(snapshot, waiting_count=2),
                        lambda: replace(snapshot, next_ready_seq=-1),
                        lambda: replace(snapshot, blocked=[])):
            with self.assertRaises(ValueError):
                factory()
        with self.assertRaises(FrozenInstanceError):
            node.generation = 1


class Phase7ProfileStorageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "profiles.sqlite"
        self.muse = build_controller(self.path)
        self.addCleanup(self.muse.repo.close)
        self.repo = self.muse.repo

    def counts(self):
        tables = ("graphs", "tasks", "graph_nodes", "task_events")
        if self.repo.is_managed_graph("g") or self.repo._conn.execute("PRAGMA user_version").fetchone()[0] == 2:
            tables += ("graph_execution", "node_schedule")
        return {t: self.repo._conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tables}

    def scheduler(self, **limits):
        return Scheduler(self.muse, execution=ExecutionPolicy(limits=ManagedGraphLimits(**limits)), max_workers=1)

    def test_unmigrated_managed_submit_writes_nothing(self):
        before = self.counts()
        with self.assertRaisesRegex(ValueError, "migrate"):
            self.scheduler().submit("g", {"a": "code"})
        self.assertEqual(self.counts(), before)

    def test_all_initial_limits_fail_before_any_insert(self):
        self.repo.migrate()
        cases = (
            (dict(nodes=1), {"a": "code", "b": "code"}, {}, "node"),
            (dict(name_bytes=3), {"雪雪": "code"}, {}, "name"),
            (dict(private_bytes=1), {"a": "code"}, {}, "private"),
            (dict(edges=1), {n: "code" for n in "abc"}, {"c": ["a", "b"]}, "edge"),
            (dict(dependency_bytes=1), {"a": "code"}, {}, "dependency"),
        )
        for limits, prompts, deps, reason in cases:
            with self.subTest(reason=reason):
                before = self.counts(), self.repo._conn.total_changes
                with patch.object(self.muse.registry, "route", side_effect=AssertionError("router ran before limits")), self.assertRaisesRegex(ValueError, reason):
                    self.scheduler(**limits).submit("g", prompts, deps)
                self.assertEqual((self.counts(), self.repo._conn.total_changes), before)

    def test_graph_id_byte_limit_and_context_limit_scope(self):
        self.repo.migrate()
        before = self.counts(), self.repo._conn.total_changes
        with self.assertRaisesRegex(ValueError, "name"):
            self.scheduler(name_bytes=3).submit("雪雪", {"a": "code"})
        self.assertEqual((self.counts(), self.repo._conn.total_changes), before)
        # context_parents bounds future summary bindings, not prerequisite edges.
        self.scheduler(context_parents=0).submit("g", {n: "code" for n in "abc"}, {"c": ["a", "b"]})
        self.assertEqual(self.repo.load_managed_graph("g")[0].limits.context_parents, 0)

    def test_utf8_quota_boundaries_include_profiles_prompts_names_and_dependencies(self):
        self.repo.migrate()
        prompts = {"雪雪": "雪", "a": "ok", "b": "🧪"}
        parents = {"雪雪": (), "a": (), "b": ("a", "雪雪")}
        profiles_bytes = len(canonical_json([asdict(p) for p in self.muse.registry.freeze()]).encode())
        limits = dict(nodes=3, edges=2, name_bytes=6, context_parents=0,
                      private_bytes=profiles_bytes + sum(len(p.encode()) for p in prompts.values()),
                      dependency_bytes=sum(len(canonical_json(p).encode()) for p in parents.values()))
        for field in ("nodes", "edges", "name_bytes", "private_bytes", "dependency_bytes"):
            with self.subTest(field=field):
                before = self.counts(), self.repo._conn.total_changes
                with patch.object(self.muse.registry, "route", side_effect=AssertionError("router ran before quotas")):
                    with self.assertRaises(ValueError):
                        self.scheduler(**{**limits, field: limits[field] - 1}).submit("图图", prompts, parents)
                self.assertEqual((self.counts(), self.repo._conn.total_changes), before)
        self.scheduler(**limits).submit("图图", prompts, parents)
        row = self.repo._conn.execute("SELECT private_bytes,private_limit FROM graph_execution").fetchone()
        self.assertEqual(tuple(row), (limits["private_bytes"], limits["private_bytes"]))

    def test_each_frozen_text_field_tampering_is_rejected_before_model_calls(self):
        self.repo.migrate()
        self.scheduler().submit("g", {"a": "code"})
        encoded = self.repo._conn.execute("SELECT profiles_json FROM graph_execution").fetchone()[0]
        for field, value in (("capabilities", ["篡改🧪"]), ("system_prompt", "篡改提示雪"),
                             ("model", "篡改模型α"), ("profile_digest", "0" * 64)):
            with self.subTest(field=field):
                profiles = json.loads(encoded)
                profiles[0][field] = value
                with self.repo._conn:
                    self.repo._conn.execute("UPDATE graph_execution SET profiles_json=?", (canonical_json(profiles),))
                before = self.repo._conn.total_changes
                with self.assertRaisesRegex(ValueError, "profile_digest"):
                    self.repo.load_managed_graph("g")
                with self.assertRaisesRegex(ValueError, "profile_digest"):
                    self.scheduler().run("g")
                self.assertEqual(self.repo._conn.total_changes, before)
        self.assertFalse(self.muse.gateway.calls)

    def test_managed_invalid_prompts_and_dependencies_write_nothing(self):
        self.repo.migrate()
        for prompt in (None, 7, "", " \n\t", "a\x00b", "x" * (MAX_TEXT_BYTES + 1),
                       "雪" * (MAX_TEXT_BYTES // 3 + 1), "\ud800"):
            with self.subTest(prompt=repr(prompt)[:60]):
                before = self.counts(), self.repo._conn.total_changes
                with self.assertRaises(ValueError):
                    self.scheduler().submit("g", {"a": prompt})
                self.assertEqual((self.counts(), self.repo._conn.total_changes), before)
        for dependencies in ({"a": ["missing"]}, {"a": ["b", "b"]},
                             {"a": ["b"], "b": ["a"]}):
            with self.subTest(dependencies=dependencies):
                before = self.counts(), self.repo._conn.total_changes
                with self.assertRaises(ValueError):
                    self.scheduler().submit("g", {"a": "code", "b": "test"}, dependencies)
                self.assertEqual((self.counts(), self.repo._conn.total_changes), before)

    def test_repository_managed_preflight_cannot_bypass_prompt_or_dag_validation(self):
        self.repo.migrate()
        for prompts, parents in (({"a": "a\x00b"}, {"a": ()}),
                                 ({"a": "code"}, {"a": ("missing",)}),
                                 ({"a": "code", "b": "test"}, {"a": ("b", "b"), "b": ()}),
                                 ({"a": "code", "b": "test"}, {"a": ("b",), "b": ("a",)})):
            with self.subTest(parents=parents):
                before = self.counts(), self.repo._conn.total_changes
                with self.assertRaises(ValueError):
                    self.repo.create_managed_graph("g", {n: Task(p) for n, p in prompts.items()},
                        parents, policy=ExecutionPolicy(), profiles=self.muse.registry.freeze(),
                        planned={n: "developer" for n in prompts})
                self.assertEqual((self.counts(), self.repo._conn.total_changes), before)

    def test_nonempty_policy_references_are_recorded_without_shared_execution(self):
        self.repo.migrate()
        policy = ExecutionPolicy(budget_scope="budget", resource_policy_id="resource", context_policy_id="context")
        scheduler = Scheduler(self.muse, execution=policy)
        scheduler.submit("g", {"a": "code"})
        self.assertEqual(self.repo.load_managed_graph("g")[0], policy)
        self.assertEqual(scheduler.run("g")["a"].status, TaskStatus.COMPLETED)
        for table in ("budget_scopes", "resource_policies", "model_calls", "task_contexts", "graph_leases"):
            self.assertEqual(self.repo._conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_initial_accounting_roots_policy_and_profiles_roundtrip(self):
        self.repo.migrate()
        scheduler = self.scheduler()
        prompts = {"z": "audit 私有", "b": "design", "a": "code"}
        tasks = scheduler.submit("g", prompts, {"a": ["b"]})
        policy, profiles, schedules = self.repo.load_managed_graph("g")
        self.assertEqual(policy, scheduler.execution)
        self.assertEqual({p.id for p in profiles}, {p.id for p in self.muse.registry.all()})
        self.assertEqual([(s.name, s.ready_seq) for s in schedules], [("a", None), ("b", 0), ("z", 1)])
        self.assertEqual([s.planned_expert_id for s in schedules], ["developer", "architect", "security"])
        self.assertTrue(all(task.expert_id is None for task in tasks.values()))
        row = self.repo._conn.execute("SELECT * FROM graph_execution").fetchone()
        expected = len(row["profiles_json"].encode()) + sum(len(p.encode()) for p in prompts.values())
        self.assertEqual((row["private_bytes"], row["private_limit"], row["next_ready_seq"]),
                         (expected, policy.limits.private_bytes, 2))
        self.assertEqual(row["policy_digest"], hashlib.sha256(row["policy_json"].encode()).hexdigest())

    def test_duplicate_graph_id_rolls_back_without_half_writes(self):
        self.repo.migrate()
        scheduler = self.scheduler()
        original = scheduler.submit("g", {"a": "code"})
        before = self.counts()
        with self.assertRaises(sqlite3.IntegrityError):
            scheduler.submit("g", {"other": "test"})
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.repo.load_graph("g")[0], original)

    def test_late_schedule_failure_rolls_back_every_created_row(self):
        self.repo.migrate()
        with self.repo._conn:
            self.repo._conn.execute(
                "CREATE TRIGGER reject_schedule BEFORE INSERT ON node_schedule "
                "BEGIN SELECT RAISE(ABORT, 'injected schedule failure'); END"
            )
        before = self.counts()
        with self.assertRaises(sqlite3.IntegrityError):
            self.scheduler().submit("g", {"a": "code", "b": "test"})
        self.assertEqual(self.counts(), before)

    def test_duplicate_task_ids_roll_back_graph_and_tasks(self):
        self.repo.migrate()
        with patch.object(self.muse, "new_task", return_value=Task("code")):
            with self.assertRaises(sqlite3.IntegrityError):
                self.scheduler().submit("g", {"a": "code", "b": "test"})
        self.assertTrue(all(count == 0 for count in self.counts().values()))

    def test_existing_task_id_conflict_rolls_back_all_managed_rows(self):
        self.repo.migrate()
        original = self.muse.submit("existing")
        before = self.counts()
        with patch.object(self.muse, "new_task", side_effect=[Task("new"), Task("conflict", id=original.id)]):
            with self.assertRaises(sqlite3.IntegrityError):
                self.scheduler().submit("g", {"a": "code", "b": "test"})
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.repo.get(original.id), original)

    def test_policy_json_tampering_without_digest_update_is_rejected(self):
        self.repo.migrate()
        self.scheduler().submit("g", {"a": "code"})
        policy = self.repo.load_managed_graph("g")[0]
        with self.repo._conn:
            self.repo._conn.execute("UPDATE graph_execution SET policy_json=?",
                (replace(policy, limits=replace(policy.limits, nodes=1)).canonical_json(),))
        with self.assertRaisesRegex(ValueError, "policy_digest"):
            self.repo.load_managed_graph("g")
        with self.assertRaisesRegex(ValueError, "policy_digest"):
            self.scheduler().run("g")
        self.assertFalse(self.muse.gateway.calls)

    def test_missing_reviewer_rejected_at_submit_and_load(self):
        self.repo.migrate()
        registry = self.muse.registry
        self.muse.registry = ExpertRegistry(e for e in registry.all() if e.id != "reviewer")
        before = self.counts(), self.repo._conn.total_changes
        with self.assertRaisesRegex(ValueError, "reviewer"):
            self.scheduler().submit("g", {"a": "code"})
        self.assertEqual((self.counts(), self.repo._conn.total_changes), before)
        self.muse.registry = registry
        self.scheduler().submit("g", {"a": "code"})
        profiles = self.repo.load_managed_graph("g")[1]
        with self.repo._conn:
            self.repo._conn.execute("UPDATE graph_execution SET profiles_json=?",
                (canonical_json([asdict(p) for p in profiles if p.id != "reviewer"]),))
        with self.assertRaisesRegex(ValueError, "profiles"):
            self.scheduler().run("g")
        self.assertFalse(self.muse.gateway.calls)

    def test_policy_digest_tampering_is_rejected_before_execution(self):
        self.repo.migrate()
        scheduler = self.scheduler()
        scheduler.submit("g", {"a": "code"})
        with self.repo._conn:
            self.repo._conn.execute("UPDATE graph_execution SET policy_digest='tampered'")
        before = self.counts()
        with self.assertRaisesRegex(ValueError, "policy_digest"):
            self.repo.load_managed_graph("g")
        with self.assertRaisesRegex(ValueError, "policy_digest"):
            scheduler.run("g")
        self.assertEqual(self.counts(), before)
        self.assertFalse(self.muse.gateway.calls)

    def test_profile_digest_tampering_and_missing_digest_are_rejected(self):
        self.repo.migrate()
        self.scheduler().submit("g", {"a": "code"})
        original = self.repo._conn.execute("SELECT profiles_json FROM graph_execution").fetchone()[0]
        for remove_digest in (False, True):
            with self.subTest(remove_digest=remove_digest):
                profiles = json.loads(original)
                if remove_digest:
                    del profiles[0]["profile_digest"]
                else:
                    profiles[0]["model"] = "tampered"
                with self.repo._conn:
                    self.repo._conn.execute("UPDATE graph_execution SET profiles_json=?", (canonical_json(profiles),))
                with self.assertRaisesRegex(ValueError, "profile_digest"):
                    self.repo.load_managed_graph("g")

    def test_matching_policy_digest_does_not_bypass_policy_validation(self):
        self.repo.migrate()
        self.scheduler().submit("g", {"a": "code"})
        original = self.repo.load_managed_graph("g")[0]
        for changes, reason in (({"mode": "unknown"}, "fifo_v1"),
                                ({"strict_shared": True}, "not implemented")):
            with self.subTest(changes=changes):
                values = json.loads(original.canonical_json())
                values.update(changes)
                encoded = canonical_json(values)
                with self.repo._conn:
                    self.repo._conn.execute(
                        "UPDATE graph_execution SET policy_json=?,policy_digest=?",
                        (encoded, json_digest(encoded)),
                    )
                with self.assertRaisesRegex(ValueError, reason):
                    self.scheduler().run("g")
                self.assertFalse(self.muse.gateway.calls)

    def test_incomplete_or_unknown_persisted_plan_is_rejected(self):
        self.repo.migrate()
        self.scheduler().submit("g", {"a": "code", "b": "test"})
        with self.repo._conn:
            self.repo._conn.execute(
                "UPDATE node_schedule SET planned_expert_id='missing' WHERE name='a'"
            )
        with self.assertRaisesRegex(ValueError, "node schedule"):
            self.scheduler().run("g")
        with self.repo._conn:
            self.repo._conn.execute("DELETE FROM node_schedule WHERE name='a'")
        with self.assertRaisesRegex(ValueError, "incomplete node schedules"):
            self.scheduler().run("g")
        self.assertFalse(self.muse.gateway.calls)

    def test_reopen_preserves_planned_worker_and_reviewer_despite_live_registry(self):
        self.repo.migrate()
        original_registry = self.muse.registry
        self.scheduler().submit("g", {"a": "design API"})
        before = self.repo.load_managed_graph("g")
        original_registry.get("architect").system_prompt = "mutated original"
        original_registry.get("architect").capabilities.append("changed")
        self.repo.close()
        recovered = build_controller(self.path)
        self.addCleanup(recovered.repo.close)
        recovered.registry = ExpertRegistry([
            ExpertSpec("developer", "Other", ["design"], "different", "changed"),
            ExpertSpec("reviewer", "Other", [], "different reviewer", "changed-reviewer"),
        ])
        self.assertEqual(recovered.repo.load_managed_graph("g"), before)
        with patch.object(recovered.registry, "route", side_effect=AssertionError("live route used")):
            done = Scheduler(recovered, execution=ExecutionPolicy()).run("g")["a"]
        self.assertEqual((done.status, done.expert_id), (TaskStatus.COMPLETED, "architect"))
        calls = recovered.gateway.calls
        profiles = {p.id: p for p in before[1]}
        self.assertEqual(calls[0].system, profiles["architect"].system_prompt)
        self.assertEqual(calls[1].system, profiles["reviewer"].system_prompt)
        self.assertTrue(all(call.model == "mock" for call in calls))
