# OpenWiki Instructions — envcite

## Scope & Page Budget

- Target **12–16 pages total** (concise, evidence-backed architecture wiki; do not create a page per file or per test).
- Cover the repository's real architecture from source code, contracts, and tests:
  1. **System Overview & Monorepo Boundaries**: independent deployment of `services/*`, single `buf` module under `proto/`, shared `libs/`, and CI routing via `ci/detect-changes.sh`.
  2. **gRPC Contracts (`proto/`)**: `envcite/canon/v1` and `envcite/consult/v3`, `buf` compatibility rules (`WIRE_JSON`), and cross-service call patterns.
  3. **Service: `services/canon/`** (Python): responsibilities, migrations, evaluation/annotation pipeline, and configuration keys.
  4. **Service: `services/consult/`** (.NET): responsibilities, API boundaries, and test strategy.
  5. **Service: `services/platform/`** (.NET Web): responsibilities, OpenAPI surface, frontend boundary, and interactions with `canon`/`consult`.
  6. **Shared Libraries (`libs/`)**:
     - `libs/dotnet/EnvCite.ServiceDefaults`
     - `libs/python/envcite-grpc`, `envcite-jobkit`, `envcite-proto`, `envcite-segmenter`
  7. **Observability & Error Handling**: standard `OTEL_*` conventions and RED metrics across services.
  8. **CI & Quality Gates (`ci/`, `.github/workflows/`)**: platform-neutral CI scripts, change detection, proto/openapi/docs checks (`ci/check-docs.py`), and offline `ci/test-*.sh` tests.

## Exclusions & Accuracy Rules

- Never inspect or cite ignored files listed in `.openwikiignore`.
- Do not copy volatile values (exact dependency versions, temporary dates, or "currently missing" notes) unless directly verified in code/tests as a structural invariant.
- Distinguish verified behavior from inferred rationale; always attach source file/test evidence claims.
- Do not modify `AGENTS.md`, `CLAUDE.md`, `services/*`, or existing `README.md` files as part of wiki generation.
- Keep `openwiki/` independent from hand-written docs (`README.md`, `CONTRIBUTING.md`, `CONFIGURATION.md`).

## Language & Searchability

- Write prose in **Traditional Chinese (繁體中文)**; keep code identifiers, file paths, gRPC/OpenAPI names, and CLI commands verbatim in English.
- Include concise English technical terms in headings or key terms so `openwiki_search` hits reliably.
