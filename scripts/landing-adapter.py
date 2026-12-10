#!/usr/bin/env python3
"""LLS-owned landing operations: one operation argv, JSON stdin/stdout, diagnostics stderr."""
import collections
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET

SCHEMA = 1
ENGINE = "balticporter-engine"
PIN_FILES = {ENGINE: "project/plugins.sbt"}
PUBLICATIONS = [(module, suffix) for module in ("lls", "lls-io") for suffix in ("_3", "_sjs1_3", "_native0.5_3")] + [("lls-port", "_3")]
PLATFORMS = ("linux-x86_64", "linux-aarch64", "macos-x86_64", "macos-aarch64", "windows-x86_64", "windows-aarch64")
CHECKS = (["Scalafmt check", "Generate port (Baltic Porter)"]
          + [f"JVM tests ({p})" for p in PLATFORMS]
          + ["Scala.js tests"]
          + [f"Native tests ({p})" for p in PLATFORMS[:-1]])
VERSION_COMMAND = "show lls/version"
PUBLISH_TASK = "root/publishLocal"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def command(argv, cwd):
    return subprocess.check_output(argv, cwd=cwd, text=True).strip()


def absolute(value, label):
    require(isinstance(value, str) and Path(value).is_absolute(), f"{label} must be an absolute path")
    return Path(value).resolve()


def context(request):
    require(request.get("schema_version") == SCHEMA, "unsupported schema_version")
    checkout = absolute(request.get("checkout"), "checkout")
    require(command(["git", "rev-parse", "--show-toplevel"], checkout) == str(checkout), "checkout must be repository root")
    head = command(["git", "rev-parse", "HEAD"], checkout)
    require(request.get("head") == head, "captured head differs from checkout HEAD")
    return checkout, head


def dirty(checkout):
    return command(["git", "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"], checkout)


def pin_data(checkout):
    require(all((checkout / name).resolve().is_relative_to(checkout) and not (checkout / name).is_symlink()
                for name in set(PIN_FILES.values())), "pin files must stay inside checkout without symlinks")
    texts = {name: (checkout / name).read_text() for name in set(PIN_FILES.values())}
    build = (checkout / "build.sbt").read_text()
    coordinate = r'"com\.kubuszok"\s*%%\s*"balticporter-engine"\s*%'
    require(len(re.findall(coordinate, build)) == 1 and len(re.findall(coordinate, texts["project/plugins.sbt"])) == 1,
            "additional engine declarations or overrides require explicit adapter support")
    require(len(re.findall(r'libraryDependencies\s*\+=\s*"com\.kubuszok"\s*%%\s*"balticporter-engine"\s*%\s*BalticPorterGen\.enginePin\(\(ThisBuild / baseDirectory\)\.value\.toPath\)', build)) == 1,
            "lls-port must read the one engine pin through BalticPorterGen.enginePin")
    require(not re.search(r'"com\.kubuszok"\s*%%\s*"balticporter-runtime[^"\n]*"', build), "new external runtime dependency requires explicit adapter policy")
    require("runtimeMode = balticporter.core.RuntimeMode.Vendored" in (checkout / "project/BalticPorterGen.scala").read_text(), "runtime must remain explicitly vendored")
    matches, pins = {}, {}
    for artifact, filename in PIN_FILES.items():
        prefix = r'^\s*' + (r'libraryDependencies\s*\+=\s*' if filename.startswith("project/") else '')
        pattern = prefix + r'"com\.kubuszok"\s*%%\s*"' + artifact + r'"\s*%\s*"([^"\n]+)"'
        found = list(re.finditer(pattern, texts[filename], re.MULTILINE))
        require(len(found) == 1, f"expected explicit unambiguous declaration for {artifact}")
        require(len({m.group(1) for m in found}) == 1, f"inconsistent declarations for {artifact}")
        matches[artifact] = found
        pins[artifact] = found[0].group(1)
    return texts, matches, pins


def describe(checkout):
    pins = pin_data(checkout)[2]
    return {"pins": pins, "pin_paths": sorted(set(PIN_FILES.values())), "required_checks": CHECKS,
            "version_lock_satisfied": True, "runtime": {"mode": "vendored", "pin": ENGINE},
            "publication_task": PUBLISH_TASK, "version_probe": VERSION_COMMAND,
            "dependency_pin_groups": {"engine": [ENGINE]},
            "toolchain": {"java": "25.0.2-zulu", "pin_path": ".sdkmanrc"},
            "workflows": [{"path": ".github/workflows/ci.yml", "name": "CI", "events": ["pull_request", "push"]},
                          {"path": ".github/workflows/release.yml", "name": "Sonatype Release", "events": ["pull_request", "push"], "required_checks": ["Publish Snapshot"], "trusted_author_only_on_pr": True}]}


def runtime_policy(request):
    require(request.get("adapter_options", {}).get("runtime_policy") == "vendored", "explicit runtime_policy=vendored required")


def repin(request, checkout):
    runtime_policy(request)
    texts, matches, actual = pin_data(checkout)
    target, expected = request.get("pins"), request.get("expected_pins")
    require(isinstance(target, dict) and set(target) == set(PIN_FILES), "pins must name only the owned engine pin; runtime is vendored")
    require(isinstance(expected, dict) and set(expected) == set(PIN_FILES), "expected_pins must name all owned pins")
    require(all(isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]*", v) for v in target.values()), "invalid version")
    # A retry may observe the complete pending repin, but must never absorb unrelated edits.
    status = dirty(checkout)
    if actual == target:
        changed = command(["git", "diff", "--name-only", "HEAD"], checkout).splitlines()
        require(set(changed) <= set(texts), "unrelated changes during repin retry")
        require(not command(["git", "ls-files", "--others", "--exclude-standard"], checkout), "untracked source during repin retry")
        return {"pins": actual, "changed_paths": sorted(changed)}
    require(not status, "repin requires a clean checkout")
    require(actual == expected, "expected_pins differ from current declarations")
    replacements = collections.defaultdict(list)
    for artifact, found in matches.items():
        if actual[artifact] != target[artifact]:
            replacements[PIN_FILES[artifact]].extend((m.start(1), m.end(1), target[artifact]) for m in found)
    require(all(not (checkout / name).is_symlink() for name in texts), "pin file may not be a symlink")
    for filename, edits in replacements.items():
        text = texts[filename]
        for start, end, value in sorted(edits, reverse=True):
            text = text[:start] + value + text[end:]
        path = checkout / filename
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
            output.write(text)
            temp = Path(output.name)
        temp.chmod(path.stat().st_mode)
        os.replace(temp, path)
    return {"pins": pin_data(checkout)[2], "changed_paths": sorted(replacements)}


def toolchain(request, checkout):
    pin = checkout / ".sdkmanrc"
    require(all(not (checkout / name).is_symlink() and (checkout / name).resolve().is_relative_to(checkout)
                for name in (".sdkmanrc", ".jvmopts")), "build options must be checkout-owned regular files")
    entries = [line.split("#", 1)[0].strip() for line in pin.read_text().splitlines()]
    require([line for line in entries if line] == ["java=25.0.2-zulu"], "LLS requires SDKMAN java=25.0.2-zulu")
    launcher = request.get("sdkman_launcher")
    require(isinstance(launcher, list) and launcher and all(isinstance(a, str) and a for a in launcher), "sdkman_launcher must be trusted argv prefix")
    require(Path(launcher[0]).is_absolute(), "SDKMAN launcher executable must be absolute")
    ivy = absolute(request.get("ivy_home"), "ivy_home")
    require(ivy != (Path.home() / ".ivy2").resolve(), "build requires an isolated Ivy home")
    options = (checkout / ".jvmopts").read_text().splitlines() if (checkout / ".jvmopts").exists() else []
    require(not any("sbt.override.build.repos" in o or "sbt.repository.config" in o or "maven.repo.local" in o for o in options), "repository overrides require separate audited configuration")
    configured = [o.split("=", 1)[1] for o in options if o.startswith("-Dsbt.ivy.home=")]
    require(len(configured) <= 1, "ambiguous Ivy home")
    require(not configured or [absolute(p, "configured Ivy home") for p in configured] == [ivy], "conflicting configured Ivy home")
    require((ivy / "local").resolve().is_relative_to(ivy), "Ivy local directory escapes isolated home")
    return launcher + ["--ivy-home", str(ivy)], ivy


def build_inputs(request, checkout):
    require(not dirty(checkout), "build requires a clean committed checkout, including untracked source")
    runtime_policy(request)
    pins = pin_data(checkout)[2]
    dependencies = request.get("dependencies", {})
    require(isinstance(dependencies, dict) and dependencies, "captured dependency identities required")
    bindings = request.get("adapter_options", {}).get("dependency_nodes", {})
    require(isinstance(bindings, dict) and set(bindings) == {"engine"}, "explicit engine dependency_nodes mapping required")
    require(all(isinstance(node, str) and node in dependencies for node in bindings.values()), "mapped dependency node is missing")
    for role, node in bindings.items():
        dependency = dependencies[node]
        require(isinstance(dependency, dict) and re.fullmatch(r"[0-9a-f]{40}", dependency.get("head", "")), "invalid dependency head")
        require(isinstance(dependency.get("version"), str), "invalid dependency version")
        require(pins[ENGINE] == dependency["version"], "engine pin differs from mapped dependency version")
    launcher, ivy = toolchain(request, checkout)
    mode = request.get("mode")
    require(mode in ("local", "central"), "mode must be local or central")
    if mode == "central":
        artifacts = {name: pins[ENGINE] for name in (ENGINE, "balticporter-api", "balticporter-frontend-spoon", "balticporter-runtime")}
        for artifact, version in artifacts.items():
            for suffix in ("_3", "_sjs1_3", "_native0.5_3"):
                require(not (ivy / "local" / "com.kubuszok" / (artifact + suffix) / version).exists(), "central mode would see local Ivy shadow artifacts")
                require(not (Path.home() / ".m2/repository/com/kubuszok" / (artifact + suffix) / version).exists(), "central mode would see Maven-local shadow artifacts")
    evidence = absolute(request.get("artifacts_dir"), "artifacts_dir")
    evidence.mkdir(parents=True, exist_ok=True)
    return launcher, evidence, ivy, pins


def owned_build(launcher, checkout, tasks, log, expected_version=None, before_publish=None, after_pre_start=None):
    derived = None
    with log.open("w") as output:
        try:
            for task in ([tasks] if isinstance(tasks, str) else tasks):
                # This adapter is configured only for its dedicated owned clone. A killed
                # earlier client may leave a server carrying another mode's Ivy/JDK inputs.
                prior = subprocess.run(launcher + [str(checkout), "shutdown"], stdout=output, stderr=subprocess.STDOUT)
                require(prior.returncode == 0, f"pre-start owned sbt shutdown failed; see {log}")
                if after_pre_start:
                    after_pre_start()
                if task == PUBLISH_TASK and before_publish:
                    before_publish()
                result = subprocess.run(launcher + [str(checkout), task], stdout=output, stderr=subprocess.STDOUT)
                require(result.returncode == 0, f"sbt failed; see {log}")
                if task == VERSION_COMMAND:
                    output.flush()
                    text = re.sub(r"\x1b\[[0-9;]*m", "", log.read_text())
                    versions = set(re.findall(r"^\[info\]\s+([A-Za-z0-9][A-Za-z0-9.+_-]*-SNAPSHOT)\s*$", text, re.MULTILINE))
                    require(len(versions) == 1, f"normal build version was missing or ambiguous; see {log}")
                    derived = versions.pop()
                    require(expected_version is None or expected_version == derived, "publication version differs from normal build-derived version")
        finally:
            shutdown = subprocess.run(launcher + [str(checkout), "shutdown"], stdout=output, stderr=subprocess.STDOUT)
            require(shutdown.returncode == 0, f"owned sbt shutdown failed; see {log}")
    return derived


def atomic_json(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        json.dump(value, output, sort_keys=True)
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())
        temp = output.name
    os.replace(temp, path)


def publication_roots(ivy, version):
    roots = [ivy / "local/com.kubuszok" / (module + suffix) / version for module, suffix in PUBLICATIONS]
    require(all(path.resolve().is_relative_to(ivy) and not path.is_symlink() for path in roots), "publication paths escape private Ivy home")
    return roots


def prepare_publication(marker_path, identity, ivy, roots):
    if marker_path.exists():
        marker = json.loads(marker_path.read_text())
        require(marker.get("input_digest") == identity and marker.get("owned_paths") == [str(p) for p in roots], "foreign publication attempt marker")
    else:
        require(not any(p.exists() for p in roots), "unmarked target-version publication exists; preserved without changes")
        marker = {"input_digest": identity, "owned_paths": [str(p) for p in roots], "archives": []}
        atomic_json(marker_path, marker)
    if any(p.exists() for p in roots) or marker.get("active_archive"):
        archive = Path(marker.get("active_archive") or ivy / "landing-archives" / uuid.uuid4().hex)
        require(archive.resolve().is_relative_to(ivy / "landing-archives"), "publication archive escapes private Ivy home")
        archive.mkdir(parents=True, exist_ok=True)
        marker["active_archive"] = str(archive)
        atomic_json(marker_path, marker)
        for path in roots:
            if path.exists():
                destination = archive / path.parent.name
                require(path.is_dir() and not destination.exists(), "ambiguous owned publication archive")
                os.rename(path, destination)
        marker["archives"].append(str(archive))
        marker["active_archive"] = None
        atomic_json(marker_path, marker)


def reconcile_publication(receipt, identity, roots):
    require(receipt.get("input_digest") == identity, "publication receipt belongs to different inputs")
    artifacts = receipt.get("artifacts", [])
    require(len(artifacts) == len(roots), "publication receipt artifact set is incomplete")
    expected = {(root.parent.name, root.name) for root in roots}
    require({(a["artifact"], a["version"]) for a in artifacts} == expected, "publication receipt coordinates differ")
    for artifact in artifacts:
        root = next(r for r in roots if (r.parent.name, r.name) == (artifact["artifact"], artifact["version"]))
        require(artifact["group"] == "com.kubuszok", "publication receipt group differs")
        for field in ("pom", "jar"):
            path = Path(artifact[field])
            require(path.resolve().is_relative_to(root) and path.is_file(), "publication receipt artifact escaped or missing")
            require(hashlib.sha256(path.read_bytes()).hexdigest() == artifact[field + "_sha256"], "publication receipt artifact hash changed")


def version(request, checkout, head):
    require(not dirty(checkout), "version probe requires a clean captured commit")
    evidence = absolute(request.get("artifacts_dir", str(checkout / "target/landing-adapter")), "artifacts_dir")
    evidence.mkdir(parents=True, exist_ok=True)
    launcher, _ = toolchain(request, checkout)
    derived = owned_build(launcher, checkout, VERSION_COMMAND, evidence / "version.log")
    require(command(["git", "rev-parse", "HEAD"], checkout) == head and not dirty(checkout), "source changed during version probe")
    return {"head": head, "version": derived}


def generated_sources(checkout, pins):
    def source_hash(files):
        digest = hashlib.sha256()
        for path in sorted(files, key=lambda p: p.relative_to(checkout).as_posix()):
            digest.update(path.relative_to(checkout).as_posix().encode() + b"\0")
            digest.update(path.read_text().replace("\r", "").encode() + b"\0")
        return digest.hexdigest()[:16]
    entry = command(["git", "ls-tree", "HEAD", "original-src/libgdx"], checkout).split()
    require(len(entry) >= 3 and entry[0] == "160000", "recorded libGDX submodule identity missing")
    expected = {"engine": pins[ENGINE], "libgdx": entry[2], "jdk": "25",
                "generator": source_hash([checkout / "project/BalticPorterGen.scala"]),
                "policy": source_hash((checkout / "lls-port/src/main/scala").rglob("*.scala"))}
    root = checkout / "target/balticporter-lls"
    marker = dict(part.split("=", 1) for part in (root / ".generated-marker").read_text().split())
    require(marker == expected, "generated marker differs from exact engine/upstream/policy/JDK inputs")
    files = sorted((root / "src_managed/main/scala").rglob("*.scala"))
    require(files, "generated collection/runtime sources missing")
    return {"marker": expected, "runtime_mode": "vendored",
            "sources": [{"path": p.relative_to(root).as_posix(), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in files]}


def test_census(checkout, started):
    counts = {}
    for report in sorted((checkout / "target/out").glob("*/scala-3.9.0/*/test-reports/TEST-*.xml")):
        if report.stat().st_mtime_ns < started:
            continue
        axis, _, module = report.relative_to(checkout / "target/out").parts[:3]
        suite = ET.parse(report).getroot()
        require(suite.tag == "testsuite", "unknown test report format")
        require(not suite.findall(".//failure") and not suite.findall(".//error"), "failed testcase in XML census")
        require(int(suite.get("tests", "0")) == len(suite.findall("testcase")), "XML test count differs from named testcases")
        row = counts.setdefault(axis, {}).setdefault(module, {"suites": 0, "tests": 0, "failed": 0, "errors": 0, "ignored": 0})
        row["suites"] += 1
        for field, attr in (("tests", "tests"), ("failed", "failures"), ("errors", "errors"), ("ignored", "skipped")):
            row[field] += int(suite.get(attr, "0"))
    for axis in ("jvm", "sjs1", "native0.5"):
        for module in ("lls", "lls-io"):
            require(counts.get(axis, {}).get(module, {}).get("tests", 0) > 0, f"no fresh test outcomes for {axis}/{module}")
    require(not any(r["failed"] or r["errors"] for modules in counts.values() for r in modules.values()), "failed test report in census")
    idle = []
    for classes in (checkout / "target/out").glob("*/scala-3.9.0/*/test-classes"):
        axis, _, module = classes.relative_to(checkout / "target/out").parts[:3]
        if any(classes.rglob("*.class")) and module not in counts.get(axis, {}):
            idle.append({"axis": axis, "module": module})
    require(not idle, f"compiled modules lack fresh XML outcomes: {idle}")
    return {"source": "fresh platform/module XML with named testcase count checked", "modules": counts,
            "compiled_without_fresh_report": [], "exclusion_reason": "none; lls-port has no tests, lls-bench is compile-only"}


def gate(request, checkout, head):
    launcher, evidence, _, pins = build_inputs(request, checkout)
    started = []
    log = evidence / "verify-local.log"
    owned_build(launcher, checkout, "verifyLocal", log, after_pre_start=lambda: started.append(time.time_ns()))
    require(command(["git", "rev-parse", "HEAD"], checkout) == head and not dirty(checkout), "source changed during gate")
    require((checkout / "target/local-verification").read_text().strip() == head, "verifyLocal did not verify captured HEAD")
    result = {"platforms": ["jvm", "js", "native"], "log": str(log), "generated_sources": generated_sources(checkout, pins), "test_census": test_census(checkout, started[0])}
    output = evidence / "lls-gate.json"
    output.write_text(json.dumps(result, indent=2) + "\n")
    return {"success": True, "head": head, "mode": request["mode"], "evidence": {"path": str(output), "sha256": hashlib.sha256(output.read_bytes()).hexdigest(), **result}}


def publish_local(request, checkout, head):
    launcher, evidence, ivy, _ = build_inputs(request, checkout)
    require(request["mode"] == "local" and ivy is not None, "publish-local requires private local mode")
    version = request.get("version")
    require(isinstance(version, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.+_-]*-SNAPSHOT", version), "publication requires explicit snapshot version")
    roots = publication_roots(ivy, version)
    inputs = {key: request.get(key) for key in ("head", "version", "dependencies", "sdkman_launcher", "mode")}
    inputs.update(pins=pin_data(checkout)[2], ivy_home=str(ivy),
                  adapter_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  options={key: value for key, value in request.get("adapter_options", {}).items() if key != "publication_receipt"})
    identity = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    receipt_path = evidence / "lls-publication.json"
    if receipt_path.exists():
        receipt = json.loads(receipt_path.read_text())
        reconcile_publication(receipt, identity, roots)
        owned_build(launcher, checkout, VERSION_COMMAND, evidence / "publication-reconcile.log", expected_version=version)
        require(command(["git", "rev-parse", "HEAD"], checkout) == head and not dirty(checkout), "source changed during reconciliation")
        return {**receipt, "reconciled": True}
    marker = evidence / "lls-publication-attempt.json"
    owned_build(launcher, checkout, [VERSION_COMMAND, PUBLISH_TASK], evidence / "publish-local.log", expected_version=version,
                before_publish=lambda: prepare_publication(marker, identity, ivy, roots))
    require(command(["git", "rev-parse", "HEAD"], checkout) == head and not dirty(checkout), "source changed during publication")
    artifacts = []
    for module, suffix in PUBLICATIONS:
            root = ivy / "local/com.kubuszok" / (module + suffix) / version
            jars, poms = sorted((root / "jars").glob("*.jar")), sorted((root / "poms").glob("*.pom"))
            require((root / "ivys/ivy.xml").is_file() and len(jars) == len(poms) == 1, f"missing or ambiguous publication: {module}{suffix}")
            pom = ET.parse(poms[0]).getroot()
            ns = {"m": "http://maven.apache.org/POM/4.0.0"} if pom.tag.startswith("{") else {}
            def value(name):
                return pom.findtext("m:" + name, namespaces=ns) if ns else pom.findtext(name)
            require((value("groupId"), value("artifactId"), value("version")) == ("com.kubuszok", module + suffix, version), "published POM coordinate mismatch")
            if module == "lls-port":
                prefix = "m:" if ns else ""
                dependencies = pom.findall(f"{prefix}dependencies/{prefix}dependency", ns)
                engines = [d for d in dependencies if d.findtext(prefix + "groupId", namespaces=ns) == "com.kubuszok" and d.findtext(prefix + "artifactId", namespaces=ns) == "balticporter-engine_3"]
                require(len(engines) == 1 and engines[0].findtext(prefix + "version", namespaces=ns) == pin_data(checkout)[2][ENGINE], "published lls-port policy links a stale engine")
            artifacts.append({"group": "com.kubuszok", "artifact": module + suffix, "version": version,
                              "pom": str(poms[0]), "jar": str(jars[0]),
                              "pom_sha256": hashlib.sha256(poms[0].read_bytes()).hexdigest(),
                              "jar_sha256": hashlib.sha256(jars[0].read_bytes()).hexdigest()})
    receipt = {"schema_version": SCHEMA, "success": True, "head": head, "version": version, "ivy_home": str(ivy), "artifacts": artifacts,
               "input_digest": identity, "publication_receipt": str(receipt_path)}
    atomic_json(receipt_path, receipt)
    return receipt


def main():
    try:
        require(len(sys.argv) == 2, "usage: landing-adapter.py describe|version|repin|gate|publish-local")
        request = json.load(sys.stdin)
        require(isinstance(request, dict), "request must be an object")
        checkout, head = context(request)
        operation = sys.argv[1]
        if operation == "describe":
            result = describe(checkout)
        elif operation == "version":
            result = version(request, checkout, head)
        elif operation == "repin":
            result = repin(request, checkout)
        elif operation == "gate":
            result = gate(request, checkout, head)
        elif operation == "publish-local":
            result = publish_local(request, checkout, head)
        else:
            raise ValueError("unsupported operation")
        print(json.dumps({"schema_version": SCHEMA, **result}))
    except (ValueError, TypeError, AttributeError, KeyError, OSError, subprocess.SubprocessError, ET.ParseError) as error:
        print(str(error), file=sys.stderr)
        print(json.dumps({"schema_version": SCHEMA, "success": False, "error": str(error)}))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
