# Repository intelligence

Before editing a package, find its callers and the tests that import it. A directory listing shows where code lives. A static import graph also shows which modules might be affected by a change. DevSquad computes that graph offline from the entire filtered snapshot, even when agents receive a subset.

## Try it in a disposable project

Run these PowerShell commands from your trusted DevSquad checkout. Use a separate target directory. This keeps the target's build settings and dependencies out of the installation process.

```powershell
$demo = Join-Path $env:TEMP ("catalog-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path "$demo/src/shop", "$demo/tests" | Out-Null
Set-Content "$demo/src/shop/__init__.py" "" -Encoding ascii
Set-Content "$demo/src/shop/items.py" "class Item: pass" -Encoding ascii
Set-Content "$demo/src/shop/cli.py" "from .items import Item", "def main(): pass" -Encoding ascii
Set-Content "$demo/tests/test_items.py" "import unittest", "from shop.items import Item" -Encoding ascii
Set-Content "$demo/pyproject.toml" '[project]', 'name = "catalog"', 'dependencies = ["httpx>=0.27"]', '[project.scripts]', 'catalog = "shop.cli:main"' -Encoding ascii

uv run devsquad init -w $demo
uv run devsquad analyze -w $demo
$p = uv run devsquad project -w $demo --json | ConvertFrom-Json
$p.summary
$p.profile.modules | Select-Object name, imports
Add-Content "$demo/src/shop/items.py" "class Order: pass" -Encoding ascii
uv run devsquad project -w $demo
uv run devsquad analyze -w $demo --refresh --json
```

The second `project` exits with 1 because the class addition invalidated the profile. A normal `analyze` would also rebuild it. Omit `-w` to select the current directory. `--workspace` is the long form.

| Command | Behavior |
| --- | --- |
| `init` | Creates local storage. No analysis or agent calls. |
| `analyze` | Checks the current files, reuses valid knowledge or builds a replacement. Initializes storage if necessary. |
| `analyze --refresh` | Builds a replacement even on a cache hit. |
| `project` | Reads and verifies, without initializing storage or writing. Missing, invalid and stale profiles produce exit 1 and no profile data. |
| `impact` | Traces importers of visible Python paths or a pending batch. Rebuilds missing, invalid or stale knowledge in memory only. |
| `run` | Automatically checks knowledge before technical calls, including on resume. Provider selection and file approval still apply. |

For `analyze --json` and `project --json`, a successful lookup has `current=true`. Inspect `previous` for the status before the operation and `rebuilt` for whether parsing was requested. A partial result can be current. Check `summary.complete`, `profile.excluded`, `profile.pruned_directories` and `profile.warnings` before drawing conclusions. A workspace or parser infrastructure error exits with 1.

## Trace change impact

The following disposable example shows a test that imports a caller of the changed module. No saved analysis or provider is needed.

```powershell
$demo = Join-Path $env:TEMP ("impact-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path "$demo/src/shop", "$demo/tests" | Out-Null
Set-Content "$demo/src/shop/__init__.py" "" -Encoding ascii
Set-Content "$demo/src/shop/items.py" "class Item: pass" -Encoding ascii
Set-Content "$demo/src/shop/cli.py" "from .items import Item" -Encoding ascii
Set-Content "$demo/tests/test_cli.py" "from shop import cli" -Encoding ascii
uv run --extra qa devsquad impact src/shop/items.py -w $demo
$r = uv run --extra qa devsquad impact src/shop/items.py -w $demo --json | ConvertFrom-Json
$r.current.transitive
$r.current.affected_tests
```

```text
Direct importers (1)
src/shop/items.py <- src/shop/cli.py
Transitive importers (1)
src/shop/items.py <- src/shop/cli.py <- tests/test_cli.py
Potentially affected tests tests/test_cli.py
```

Read each arrow as “is imported by” from left to right. In JSON, each entry in `direct` or `transitive` is an array starting at a selected file and ending at its importer. Each hop represents a static internal import. [The traversal](../src/devsquad/repository/impact.py) reverses those edges and visits all selected files first, then their immediate importers, then the next layer. This breadth-first search gives one shortest explanation per other file. Sorting each set of candidates breaks ties. Visiting each file once stops cycles. Selected files remain roots even when they import one another. A selected test also appears in `affected_tests`.

Pass additional paths separated by spaces. Use exact, visible, workspace-relative Python paths with forward slashes. Missing, excluded and unsafe paths fail together with exit 1. `changes` labels the paths `specified`. The command does no Git comparison and has no earlier file contents in this mode. `proposed` and `interface_risks` are null.

### Preview a pending batch

Continue in the same disposable project. The mock proposes a version of `double` that drops the optional argument. The initial workflow pauses with exit 3.

```powershell
Set-Content "$demo/squad_demo.py" "def double(x, scale=1): return x * scale" -Encoding ascii
Set-Content "$demo/client.py" "from squad_demo import double" -Encoding ascii
$pending = uv run --extra qa devsquad run "Double an integer" --mock --allow-edits --review-changes -w $demo --json | ConvertFrom-Json
uv run --extra qa devsquad diff $pending.run_id -w $demo
$p = uv run --extra qa devsquad impact --run-id $pending.run_id -w $demo --json | ConvertFrom-Json
$p.changes
$p.interface_risks
$p.proposed.direct
```

Expect `squad_demo.py` to be `modified`, a `parameters_changed` warning for `double` and a direct path to `client.py`. Only actual additions and modifications relative to the checkpoint appear in `changes`. The command checks the manifest, permissions and size limits and reports the same proposal ID as `diff`. Drift stops the preview. Neither source nor test previews write files or grant approval.

The `cache` field describes the saved profile before inspection. Only a current profile is reused. Otherwise the command parses current files in memory. Compare `current` and `proposed` separately. Adding a module can resolve an earlier missing import. Breaking its syntax can hide a previous caller. Each view records its own fingerprint, scan exclusions, pruned directories, warnings and counts of unresolved and ambiguous imports. Counts cover the whole view. Missing edges can reflect incomplete evidence, dynamic imports or package initialization. Test names and import paths cannot establish coverage or justify skipping other tests.

The isolated parser compares public-by-name classes, functions and direct methods in edited files. It flags disappeared names, changes of kind including async transitions, and changes to the syntax tree of parameters, including defaults and parameter annotations. The comparison discards source locations and keeps expression text out of the report. An unreadable syntax tree yields `unavailable`. An additive optional parameter can trigger a warning. A changed body, return annotation, private method such as `__init__`, decorator or dynamic export can escape detection. Review the diff and run tests even when the list is empty.

## Read the evidence

```mermaid
flowchart LR
    W[Workspace scan] --> F[Filtered snapshot]
    F --> C{Valid current profile?}
    C -->|Yes| P[Typed project profile]
    C -->|No or refresh| A[Parse Python and TOML]
    A --> G[Resolve imports and cycles]
    G --> S[Atomic replacement]
    S --> P
    P --> H[Bounded role hints]
    F --> T[Technical role inputs]
    H --> T
    P --> D[CLI report]
```

The diagram shows a write-capable lookup. A `project` miss ends at the freshness check. An `impact` miss skips publication.

In the catalog example, the observed statement `from .items import Item` has source `.items` and member `Item`. The analyzer infers an internal edge from `shop.cli` to `shop.items`. The test file points to the same module. Those two edges identify places to inspect before renaming the class. They cannot prove that the test actually exercises it.

| Observation | Interpretation and limits |
| --- | --- |
| Eligible paths, byte counts, lines, README and pyproject files | Inventory of visible files. Directory lists are derived from Python paths. A README's presence says nothing about accuracy. |
| Python classes, direct methods, functions, async definitions and lines | Top-level definitions and direct methods only. `public_by_name` follows the leading underscore convention. Exports through `__all__`, inherited methods and conditional definitions can differ. |
| Root `[project]` table | Project name, distribution names from dependencies and optional groups, and simple console script targets. Version constraints, URLs, build code and free-form descriptions stay out of the profile. Nested pyprojects are inventoried only. |
| Main guard, `__main__.py`, script declaration | Candidate entry points. No invocation or verification that the target exists. |
| Test paths and imports of unittest or pytest in test files | Naming and import evidence only. WASI QA still uses standard-library unittest discovery. |
| Source directories, package initializers and import edges | Structural evidence. DevSquad assigns no architecture or application framework label. |

### Static parsing

An abstract syntax tree (AST) represents syntax as nodes. Reading a function node gives its name and line without calling it. The [parser](../src/devsquad/repository/parser.py) calls `ast.parse` on decoded text, inspects direct definitions and walks the tree for imports, including conditional and function-local imports. It uses `tomllib` on the root project metadata. It never imports target modules, evaluates decorators, follows dependency URLs or runs a build backend. The syntax accepted depends on the installed Python.

A syntax error, invalid supported configuration, excessive identifier length or excessive expansion of a from-import produces a warning for the eligible file. Other files remain available. Parse failures omit extracted facts for that file. The original snapshot and manifest still include its eligible bytes.

### Dependency resolution

1. Convert Python paths to dotted names relative to the project root or `src/`. A package initializer represents its containing package. An invalid or duplicate module name produces a warning.
2. Resolve leading dots against the importing package. One dot stays in the package, two go up one level. A climb above the package stays unresolved.
3. For `from a import b`, try the module `a.b` first, then the base module `a`. The latter implies only a dependency on the base. It cannot certify the member. Ambiguous targets remain ambiguous.
4. Prefer a local candidate. Otherwise compare an absolute root with `sys.stdlib_module_names` and declared distributions using lower case and hyphen-to-underscore normalization. A declared match is a heuristic. Import and distribution names can differ. Other imports remain unresolved, including undeclared third-party packages.
5. Follow the internal edges from each module. If two modules can each reach the other, they belong to the same strongly connected component. `cycles` lists those groups and self-imports. A group is sorted by name, not execution order. A conditional import can create a static cycle that never runs.

Dynamic imports, namespace package search order, implicit package initialization, re-exports, installed distributions and runtime changes to the import path are outside this model. Repeated identical imports collapse to one source/member pair. Several pairs can point to one module.

## Persistence and invalidation

[Workspace discovery](../src/devsquad/tools/workspace.py) supplies one snapshot to analysis and the workflow. The SHA-256 fingerprint covers a sorted JSON representation of eligible relative paths and exact decoded content. Renaming, adding, deleting or editing visible files changes the input, even if a timestamp is preserved. Ignored content is never read for fingerprinting. Aggregate exclusion, pruned-directory and language counts are checked separately. Changes entirely inside a pruned tree are invisible.

[Storage](../src/devsquad/repository/storage.py) checks the schema, interpreter version, inventory, checksum, fingerprint and counts before reuse. The Git-ignored `.devsquad/project.json` holds one version-1 profile and its checksum. A full rebuild avoids tracking downstream imports when a package appears or disappears. The workspace writer lock protects updates. A replacement is prepared in the same directory and published atomically. Parser failure leaves an earlier artifact intact. A later write, including publication of QA tests, can make it stale immediately. The next lookup checks again.

The checksum detects accidental damage. Anyone with local write access could forge an artifact. Knowledge never authorizes file edits, replaces the per-file workflow manifest or participates in approval IDs. It lives outside checkpoints, so older runs need no migration.

## Agent context and measurement

The Product Manager receives the feature alone. Imports cannot establish product intent, and this role has no snapshot permission. Each technical role receives the entire filtered snapshot by default. [Opt-in selection](context-efficiency.md#selecting-whole-files) uses the current import graph to rank complete files. A separate optional `internal_imports` map describes relationships within each view. Keys are importers, values are sorted local targets. Both must correspond to Python paths in that view.

| Role | Reason for the selection |
| --- | --- |
| Architect | Inspect dependencies originating in application modules when choosing component boundaries. |
| Developer | Find callers and dependencies where either endpoint has a module segment mentioned as a word in the ticket. Matching ignores case. |
| QA | Locate existing test modules importing the proposed source modules. |
| Reviewer | Inspect incoming and outgoing dependencies touching proposed source modules. |

Empty maps and maps exceeding 512 compact JSON bytes are omitted in full. An absent edge has no implication about behavior. No comments, snippets, summaries or cached instructions are added. The shared untrusted-input instruction and decoded secret scan apply. [Context efficiency](context-efficiency.md#repository-import-hints) records exact per-role costs.

The CLI reports `elapsed_seconds` through summary construction, including discovery, cache checks and any writes. `profile.analysis_seconds` measures the original extraction from an existing snapshot, including parser startup. A hit retains the original number. `profile_bytes` measures compact UTF-8 profile JSON before the checksum wrapper. Neither number measures provider consumption.

A synthetic catalog run with the four Python files above plus a README, one malformed Python file and one JavaScript file examined eight entries. Six were analyzed, one excluded and one failed parsing. It reported two symbols, two internal imports and 112 Python bytes with LF endings. The measured profile was 1,826 bytes. Extraction took 0.257 seconds and a later read-only check took 0.055 seconds. Timing, line endings and serialized duration precision vary.

## Safety and scope

- The scan accepts the existing UTF-8 Python, README.md and pyproject.toml subset. Limits remain 60,000 bytes per file, 300 eligible files and 200,000 total characters. Exceeding an aggregate limit stops the operation. Excluded files are counted by reason without publishing names. Common non-Python extensions provide aggregate language hints only.
- Examined entries equal analyzed files plus parse failures plus excluded files. A README counts as inventoried. Python size totals include tests and syntax failures. Pruned directories are counted separately without walking their contents. Root DevSquad storage is outside the inventory. Completeness describes scan coverage, never proof that every import resolves.
- Hidden and dependency directories, nested repositories, unsafe links, sensitive paths, apparent secrets and control bytes are filtered. The workspace rejects linked roots and linked storage targets. Secret detection is heuristic. Module names, paths, symbol names and dependency names can themselves be confidential. Protect local storage and use one writer. Concurrent hostile filesystem changes are outside the protection offered here.
- The trusted parser runs in a temporary directory with isolated Python startup (`-I -S`), JSON over pipes, suppressed stderr and a five-second timeout. There is no separate OS memory quota. This isolates parser failures and limits ambient imports. WASI remains the separate execution boundary for generated tests. Cache size is capped at 16 MiB. No model, network service, shell command from the project or package installation is required by analysis.

## Extend it

Start with [the synthetic examples](../tests/unit/test_repository.py). Add a typed observation in [models.py](../src/devsquad/repository/models.py), extract only necessary fields in the parser, resolve cross-file facts in [analysis.py](../src/devsquad/repository/analysis.py) or [imports.py](../src/devsquad/repository/imports.py), and expose the result through [project_cli.py](../src/devsquad/project_cli.py). Bump the profile version for incompatible shapes or changed inference rules. Test invalidation and malicious inputs. Keep any agent projection separate in [context.py](../src/devsquad/repository/context.py) and demonstrate its byte cost and correctness before expanding it.
