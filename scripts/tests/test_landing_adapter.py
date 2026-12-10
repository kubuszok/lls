"""LLS adapter proof with temporary git sources and a fake SDKMAN launcher; no JVM/network."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ADAPTER = Path(__file__).resolve().parents[1] / "landing-adapter.py"
SPEC = importlib.util.spec_from_file_location("adapter", ADAPTER)
adapter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(adapter)
OLD, NEW = (letter * 40 + "-SNAPSHOT" for letter in ("a", "b"))
VERSION = "0.3.0-42-gabcdef1-SNAPSHOT"
FAKE = r'''
import hashlib, json, os, pathlib, subprocess, sys
assert sys.argv[1] == "--ivy-home"
ivy, root, tasks = pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]), sys.argv[4]
target = root / "target"
target.mkdir(exist_ok=True)
with (target / "calls.jsonl").open("a") as out:
    out.write(json.dumps(sys.argv[1:]) + "\n")
config = json.loads((target / "fake-config.json").read_text())
if tasks == "shutdown":
    prior = target / "fake-server-ivy"
    if config.get("old_reports_on_stop") and prior.exists() and prior.read_text() == "/previous/local/ivy":
        for module in ("lls", "lls-io"):
            xml = target / "out/native0.5/scala-3.9.0" / module / "test-reports/TEST-Suite.xml"
            xml.parent.mkdir(parents=True, exist_ok=True)
            xml.write_text('<testsuite tests="1" failures="0" errors="0"><testcase name="old local proof"/></testsuite>')
    (target / "fake-server-ivy").unlink(missing_ok=True)
    sys.exit(0)
server = target / "fake-server-ivy"
if server.exists():
    assert server.read_text() == sys.argv[2], "attached stale server with wrong Ivy home"
else:
    server.write_text(sys.argv[2])
if config.get("fail"):
    sys.exit(7)
if tasks == "show lls/version":
    print("[info] " + config["version"])
    sys.exit(0)
if tasks == "show ThisBuild / version":
    print("[info] " + config["pin"])
    sys.exit(0)
if tasks == "root/publishLocal":
    coordinates = [(m, s) for m in ("lls", "lls-io") for s in ("_3", "_sjs1_3", "_native0.5_3")] + [("lls-port", "_3")]
    for module, suffix in coordinates:
        if config.get("missing_artifact") and module == "lls-port":
            continue
        base = ivy / "local/com.kubuszok" / (module + suffix) / config["version"]
        for directory in ("ivys", "jars", "poms"):
            (base / directory).mkdir(parents=True, exist_ok=True)
        (base / "ivys/ivy.xml").write_text("<ivy-module/>")
        (base / "jars/library.jar").write_bytes(b"mock jar")
        engine = "stale-SNAPSHOT" if config.get("stale_policy") else config["pin"]
        dependency = f"<dependencies><dependency><groupId>com.kubuszok</groupId><artifactId>balticporter-engine_3</artifactId><version>{engine}</version></dependency></dependencies>" if module == "lls-port" else ""
        (base / "poms/library.pom").write_text(f"<project><groupId>com.kubuszok</groupId><artifactId>{module}{suffix}</artifactId><version>{config['version']}</version>{dependency}</project>")
    sys.exit(0)
assert tasks == "verifyLocal"
head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
(target / "local-verification").write_text(head)
def source_hash(files):
    h = hashlib.sha256()
    for path in sorted(files, key=lambda p:p.relative_to(root).as_posix()):
        h.update(path.relative_to(root).as_posix().encode() + b"\0")
        h.update(path.read_text().replace("\r", "").encode() + b"\0")
    return h.hexdigest()[:16]
upstream = subprocess.check_output(["git", "ls-tree", "HEAD", "original-src/libgdx"], cwd=root, text=True).split()[2]
generated = target / "balticporter-lls"
(generated / "src_managed/main/scala").mkdir(parents=True, exist_ok=True)
(generated / "src_managed/main/scala/Collections.scala").write_text("class Collections {}")
marker = dict(engine=config["pin"], libgdx=upstream, jdk="17" if config.get("wrong_jdk_marker") else "25", generator=source_hash([root / "project/BalticPorterGen.scala"]), policy=source_hash((root / "lls-port/src/main/scala").rglob("*.scala")))
(generated / ".generated-marker").write_text(" ".join(k+"="+v for k,v in marker.items()))
for module in ("lls", "lls-io"):
    for axis in ("jvm", "sjs1", "native0.5"):
        if config.get("missing_native") and axis == "native0.5":
            continue
        xml = target / "out" / axis / "scala-3.9.0" / module / "test-reports/TEST-Suite.xml"
        xml.parent.mkdir(parents=True, exist_ok=True)
        xml.write_text('<testsuite tests="2" failures="0" errors="0" skipped="0"><testcase name="a"/><testcase name="b"/></testsuite>')
        if config.get("stale_xml"):
            os.utime(xml, (1, 1))
if config.get("mutate_source"):
    (root / "build.sbt").write_text((root / "build.sbt").read_text() + "// unexpected edit\n")
'''


class AdapterTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="lls adapter ")
        self.addCleanup(self.temp.cleanup)
        self.root = (Path(self.temp.name) / "checkout with spaces")
        self.root.mkdir()
        self.root = self.root.resolve()
        (self.root / "project").mkdir()
        (self.root / "project/plugins.sbt").write_text(f'libraryDependencies += "com.kubuszok" %% "balticporter-engine" % "{OLD}"\naddSbtPlugin("com.kubuszok" % "sbt-kubuszok" % "0.2.6")\n')
        (self.root / "project/BalticPorterGen.scala").write_text("runtimeMode = balticporter.core.RuntimeMode.Vendored\n")
        (self.root / "build.sbt").write_text('val scala3 = "3.9.0"\nlibraryDependencies += "com.kubuszok" %% "balticporter-engine" % BalticPorterGen.enginePin((ThisBuild / baseDirectory).value.toPath)\n')
        policy = self.root / "lls-port/src/main/scala/Policy.scala"
        policy.parent.mkdir(parents=True)
        policy.write_text("class Policy {}\n")
        (self.root / ".gitignore").write_text("target/\n")
        (self.root / ".sdkmanrc").write_text("java=25.0.2-zulu\n")
        self.ivy = (Path(self.temp.name) / "private ivy").resolve()
        self.fake = Path(self.temp.name) / "fake sdkman.py"
        self.fake.write_text(FAKE)
        self.git("init", "-q")
        self.git("config", "user.name", "Adapter Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.commit()
        (self.root / "original-src/libgdx").mkdir(parents=True)
        self.git("update-index", "--add", "--cacheinfo", "160000," + self.head + ",original-src/libgdx")
        self.git("commit", "-qm", "record upstream")
        self.head = self.git("rev-parse", "HEAD")
        self.configure()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True, stderr=subprocess.PIPE).strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        self.head = self.git("rev-parse", "HEAD")

    def configure(self, **changes):
        (self.root / "target").mkdir(exist_ok=True)
        (self.root / "target/fake-config.json").write_text(json.dumps({"pin": OLD, "version": VERSION, **changes}))

    def request(self, **changes):
        return {"schema_version": 1, "checkout": str(self.root), "head": self.head, "mode": "local", "ivy_home": str(self.ivy),
                "artifacts_dir": str(self.root / "target/evidence"), "sdkman_launcher": [sys.executable, str(self.fake)],
                "dependencies": {"producer": {"head": "a" * 40, "version": OLD}},
                "adapter_options": {"runtime_policy": "vendored", "dependency_nodes": {"engine": "producer"}}, **changes}

    def call(self, operation, success=True, **changes):
        result = subprocess.run([sys.executable, str(ADAPTER), operation], input=json.dumps(self.request(**changes)), text=True, capture_output=True)
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr)
        return json.loads(result.stdout)

    def calls(self):
        raw = [json.loads(line) for line in (self.root / "target/calls.jsonl").read_text().splitlines()]
        self.assertTrue(all(call[:2] == ["--ivy-home", str(self.ivy)] for call in raw))
        return [call[2:] for call in raw]

    def test_describe_declares_only_real_pin_and_vendored_runtime(self):
        result = self.call("describe")
        self.assertEqual(result["pins"], {adapter.ENGINE: OLD})
        self.assertEqual(result["runtime"]["mode"], "vendored")
        self.assertFalse(self.git("status", "--porcelain"))

    def test_repin_is_narrow_idempotent_and_preserves_current_versions(self):
        result = self.call("repin", pins={adapter.ENGINE: NEW}, expected_pins={adapter.ENGINE: OLD})
        self.assertEqual(result["changed_paths"], ["project/plugins.sbt"])
        self.assertEqual(self.call("repin", pins={adapter.ENGINE: NEW}, expected_pins={adapter.ENGINE: OLD})["pins"], {adapter.ENGINE: NEW})
        self.assertIn('"0.2.6"', (self.root / "project/plugins.sbt").read_text())
        self.assertIn('"3.9.0"', (self.root / "build.sbt").read_text())

    def test_invented_runtime_pin_and_wrong_policy_refuse(self):
        self.call("repin", success=False, pins={adapter.ENGINE: NEW, "balticporter-runtime": NEW}, expected_pins={adapter.ENGINE: OLD})
        self.call("repin", success=False, pins={adapter.ENGINE: NEW}, expected_pins={adapter.ENGINE: OLD}, adapter_options={"runtime_policy": "align"})
        self.assertFalse(self.git("status", "--porcelain"))

    def test_extra_engine_override_and_changed_policy_binding_refuse(self):
        path = self.root / "project/plugins.sbt"
        original = path.read_text()
        path.write_text(original + f'dependencyOverrides += "com.kubuszok" %% "balticporter-engine" % "{OLD}"\n')
        self.commit()
        self.call("describe", success=False)
        path.write_text(original)
        build = self.root / "build.sbt"
        build.write_text(build.read_text().replace("BalticPorterGen.enginePin((ThisBuild / baseDirectory).value.toPath)", '"stale-SNAPSHOT"'))
        self.commit()
        self.call("describe", success=False)

    def test_full_gate_censuses_real_modules_and_generated_inputs(self):
        result = self.call("gate")
        self.assertEqual(self.calls(), [[str(self.root), "shutdown"], [str(self.root), "verifyLocal"], [str(self.root), "shutdown"]])
        self.assertEqual(result["evidence"]["platforms"], ["jvm", "js", "native"])
        self.assertEqual(result["evidence"]["generated_sources"]["runtime_mode"], "vendored")
        self.assertEqual(result["evidence"]["test_census"]["modules"]["native0.5"]["lls-io"]["tests"], 2)

    def test_wrong_jdk_marker_missing_platform_and_stale_xml_refuse(self):
        for config in ({"wrong_jdk_marker": True}, {"missing_native": True}, {"stale_xml": True}):
            self.configure(**config)
            self.call("gate", success=False)

    def test_failed_build_shuts_down_and_source_changes_never_pass(self):
        self.configure(fail=True)
        self.call("gate", success=False)
        self.assertEqual(self.calls()[-1][1], "shutdown")
        self.configure(mutate_source=True)
        self.call("gate", success=False)

    def test_missing_dependency_wrong_head_dirty_tree_and_jdk_fail_before_launch(self):
        self.call("gate", success=False, dependencies={})
        self.call("gate", success=False, head="c" * 40)
        (self.root / "Sneaky.scala").write_text("class Sneaky {}")
        self.call("gate", success=False)
        (self.root / "Sneaky.scala").unlink()
        (self.root / ".sdkmanrc").write_text("java=22.0.2-graalce\n")
        self.commit()
        self.call("gate", success=False)
        self.assertFalse((self.root / "target/calls.jsonl").exists())

    def test_version_is_actual_consumer_dynver(self):
        self.assertEqual(self.call("version")["version"], VERSION)
        self.assertNotEqual(VERSION, self.head + "-SNAPSHOT")
        self.assertEqual([call[1] for call in self.calls()], ["shutdown", "show lls/version", "shutdown"])

    def test_central_gate_clears_surviving_wrong_ivy_server_before_task(self):
        (self.root / "target/fake-server-ivy").write_text("/previous/local/ivy")
        self.call("gate", mode="central")
        self.assertEqual([call[1] for call in self.calls()], ["shutdown", "verifyLocal", "shutdown"])
        self.assertFalse((self.root / "target/fake-server-ivy").exists())

    def test_reports_written_by_old_server_during_pre_stop_do_not_prove_new_gate(self):
        self.configure(old_reports_on_stop=True, missing_native=True)
        (self.root / "target/fake-server-ivy").write_text("/previous/local/ivy")
        self.call("gate", success=False, mode="central")

    def test_publication_manifest_includes_jvm_policy_and_no_bench_or_fake_platforms(self):
        self.call("publish-local", success=False, version=NEW)
        self.assertNotIn("root/publishLocal", [call[1] for call in self.calls()])
        result = self.call("publish-local", version=VERSION)
        self.assertEqual({a["artifact"] for a in result["artifacts"]}, {m+s for m,s in adapter.PUBLICATIONS})
        self.assertEqual(len(result["artifacts"]), 7)
        self.assertTrue(all(a["version"] == VERSION for a in result["artifacts"]))
        self.assertEqual([call[1] for call in self.calls()[-5:]], ["shutdown", "show lls/version", "shutdown", "root/publishLocal", "shutdown"])

    def test_stale_policy_engine_dependency_refuses_publication(self):
        self.configure(stale_policy=True)
        self.call("publish-local", success=False, version=VERSION)

    def test_complete_receipt_reconciles_then_detects_hash_drift(self):
        result = self.call("publish-local", version=VERSION)
        self.assertTrue(self.call("publish-local", version=VERSION)["reconciled"])
        self.assertEqual(sum(call[1] == "root/publishLocal" for call in self.calls()), 1)
        Path(result["artifacts"][0]["jar"]).write_bytes(b"corrupt")
        self.call("publish-local", success=False, version=VERSION)

    def test_owned_partial_attempt_archives_all_data_and_retries(self):
        self.configure(missing_artifact=True)
        self.call("publish-local", success=False, version=VERSION)
        original = self.ivy / "local/com.kubuszok/lls_3" / VERSION / "jars/library.jar"
        original.write_bytes(b"preserved partial")
        self.configure()
        self.call("publish-local", version=VERSION)
        archived = list((self.ivy / "landing-archives").glob("*/lls_3/jars/library.jar"))
        self.assertEqual(archived[0].read_bytes(), b"preserved partial")
        self.assertEqual(original.read_bytes(), b"mock jar")

    def test_foreign_unmarked_version_and_central_shadow_refuse(self):
        foreign = self.ivy / "local/com.kubuszok/lls_3" / VERSION
        foreign.mkdir(parents=True)
        (foreign / "keep").write_text("foreign")
        self.call("publish-local", success=False, version=VERSION)
        self.assertEqual((foreign / "keep").read_text(), "foreign")
        (self.ivy / "local/com.kubuszok/balticporter-engine_3" / OLD).mkdir(parents=True)
        self.call("gate", success=False, mode="central")


if __name__ == "__main__":
    unittest.main()
