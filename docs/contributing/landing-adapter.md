# LLS landing adapter

`scripts/landing-adapter.py` is the LLS-owned implementation of the generic landing controller's schema-version-1 JSON protocol. It runs no push, PR update, merge, rebase or commit. Python 3.9 or newer is sufficient. Initial real integration stops before any push.

The implementation was prepared against `7fc61c3389a8ea73b5e8dd325b1877156173da0e`, using `CLAUDE.md`, current build/generator sources, CI workflows, and local API skill references. Existing Scala 3.9.0, sbt 2.1.2, sbt-kubuszok 0.2.6, MUnit 1.3.6, munit-scalacheck 1.3.1 and ScalaCheck 1.20.0 versions remain unchanged.

Pass one operation argv (`describe`, `version`, `repin`, `gate`, `publish-local`), a JSON request on stdin, and read one JSON object from stdout. Diagnostics go to stderr; nonzero exit means failure. Every request requires `schema_version: 1`, absolute `checkout`, and `head` equal to its current full commit. Commands are executed with argv arrays, without shell evaluation.

`describe` reads the current pin, owned pin path, toolchain and exact CI requirements. The sole pin key is `balticporter-engine`, declared once in `project/plugins.sbt`. `lls-port` reads that same version through `BalticPorterGen.enginePin`; additional declarations/overrides refuse. There is no separate runtime artifact pin: the generator explicitly uses `RuntimeMode.Vendored`. The adapter declares that policy rather than inventing a runtime dependency.

`repin` requires `pins` and `expected_pins` containing exactly that engine key, plus `adapter_options.runtime_policy: "vendored"`. It checks old values and edits only the literal owned declaration. A complete pending repin can be reconciled on retry; unrelated dirty or untracked sources stop it. The controller creates the signed commit afterward.

Build requests require a clean committed source tree, including untracked sources, and:

- `sdkman_launcher`: trusted executable argv prefix, such as `["/absolute/path/to/sbt-sdkman.sh"]`;
- `ivy_home`: explicit isolated absolute Ivy home;
- `artifacts_dir`: absolute evidence directory outside source paths or under ignored `target/`;
- `mode`: `local` for the shared private batch publication home, or `central` for a separate empty local-artifact home;
- `dependencies`: configured node IDs mapped to captured `{head, version}` objects;
- `adapter_options`: `{"runtime_policy":"vendored","dependency_nodes":{"engine":"<configured producer node ID>"}}`.

The mapped engine version must equal the actual owned pin. Unsupported or missing mappings fail closed. Central mode refuses same-version artifacts in its isolated Ivy home or Maven local. The user's default Ivy home is never selected or modified.

Each build uses `launcher + ["--ivy-home", ivy_home, checkout, one_command_string]`. The launcher selects committed `.sdkmanrc` Java `25.0.2-zulu` through SDKMAN, scopes Ivy selection internally, and executes plain `sbt --client`. No caller environment prefixes or source/build-option mutations are used. `.jvmopts` is optional here; conflicting Ivy settings and repository overrides are refused. Memory options belong in that file. Before each version/gate/publication task it stops any surviving server of the configured dedicated owned clone through the same flags, so a client cannot reuse stale local-Ivy state during Central proof after an interrupted process. It also shuts down in a `finally` path, including failure. This pre-start reset is authorized only for the dedicated owned clone; ordinary checkouts and other owners' servers are excluded.

`version` accepts the common checkout/head/launcher/Ivy fields, with optional `artifacts_dir` defaulting to ignored `target/landing-adapter`. It runs `show lls/version` for an actual published project, requires one unambiguous snapshot version, returns `{head, version}`, and checks source identity again. Resolve this after the final signed repin commit. Normal consumer dynver versions remain distinct from the engine's hash snapshot; no version override is applied.

`gate` runs the full committed `verifyLocal` alias, currently `ci-jvm-3 ; test-js-3 ; test-native-3 ; markVerified`. It checks exact HEAD, cleanliness and the resulting `target/local-verification` stamp. It records `platforms: ["jvm","js","native"]` and a fresh XML census for the real tested modules `lls` and `lls-io`. XML testcase counts are checked against named testcase entries; failures, errors, stale reports, missing platforms and unexplained compiled test modules stop the gate. There are no copied SSG exclusions. `lls-port` has no tests and `lls-bench` is compile-only in the actual aliases.

The gate independently verifies the generated marker's engine pin, recorded libGDX gitlink, generator hash, policy source hash and JDK 25. It records all generated source paths/digests and vendored-runtime mode. Generation input is `original-src/libgdx`, at the commit recorded in the verified consumer tree; do not copy dirty upstream files or edit generated output.

`publish-local` requires the captured normal build-derived project `version`. It probes it again before the unambiguous scoped aggregate task `root/publishLocal`, never forces `<head>-SNAPSHOT`, and checks all seven actual platform coordinates: `lls_3`, `lls_sjs1_3`, `lls_native0.5_3`, the corresponding three `lls-io` coordinates, and `lls-port_3`. The root project ID is `root` (`lazy val root` in `build.sbt`); `lls-build` is its display name. Benchmark and root projects are not published, and policy has no JS/Native variants. POM identities must match exactly; the policy POM must depend on the exact current engine. Returned artifact objects contain `group`, `artifact`, `version`, `pom`, `jar`, and both SHA-256 digests, alongside actual `ivy_home`.

Published sbt-kubuszok 0.2.6 installs `GitVersioning.projectSettings` with project `git.useGitDescribe := true`; an untagged commit gets the `SNAPSHOT` suffix. Its sbt-git 2.2.0 dependency chooses override, release tag, described version, then commit version, with a current-date fallback only when no Git version is available. `ThisBuild / version` may therefore differ from published project versions. The adapter does not accept a fallback timestamp or copy the engine's private version override. `ci-release` uses `+publishSigned` without a separate CI version algorithm. Every POM must still equal the captured published-project version.

Publication atomically saves `lls-publication.json` in `artifacts_dir` before stdout. Matching complete receipts are revalidated against input identity and artifact hashes, normal dynver is re-probed, and no duplicate publication occurs. A durable attempt marker claims only absent exact target-version directories. Matching owned partial attempts preserve those directories in a unique `ivy_home/landing-archives/` directory before republishing; interrupted archive progress resumes. Foreign/unmarked directories or changed complete-receipt hashes refuse without deleting or overwriting them. A different source/configuration identity needs a fresh evidence directory.

Windows Native CI failed on master `7fc61c33` because `choco install llvm --yes` retained LLVM 20.1.8 while MSVC 14.52 headers required Clang 22 (`STL1000`): [CI run](https://github.com/kubuszok/lls/actions/runs/47511965266), [failed job](https://github.com/kubuszok/lls/actions/runs/47511965266/job/145650212932). The isolated change upgrades LLVM instead. Fresh `Native tests (windows-x86_64)` CI must prove the repair. The same head's [Sonatype Release run](https://github.com/kubuszok/lls/actions/runs/47511965252) succeeded. Its existing JDK 17 override is preserved; local verification/publication uses requested JDK 25, so record the different generation major rather than claiming the static difference is an observed release defect.

Windows Coursier bootstrapping also requires external `unzip`, which a current MinGit runner may lack. `setup-scala` now installs the [Chocolatey Info-ZIP package](https://community.chocolatey.org/packages/unzip) only when `unzip.exe` is missing, checks the installation exit code, then resolves and executes `unzip -v` before the unchanged setup-action 3.0.2. The same prerequisite is used by SGE and SSG; [setup-action 3.0.3's deployed Windows ZIP code](https://github.com/coursier/setup-action/blob/v3.0.3/dist/index.js#L23408-L23415) still calls external unzip. No JDK, action or dependency version is changed. Local actionlint/YAML parsing is not a Windows installation test; fresh Windows CI must validate it.

Offline tests launch no JVM or network operations:

```sh
python3 -m unittest discover -s scripts/tests -p test_landing_adapter.py -v
```

Real generation, builds, publication and refreshed CI remain the subsequent parent-run integration gate.
