<img src="assets/banner-201miles.png" width="100%" alt="201miles adaptive installer banner: a buoy tender laying a line of buoys">

# 201miles-adaptive-installer

**Beyond mile 200, the sea is free.**

A local-first, verifiable installer that composes AI-agent systems from declarative recipes —
the adaptive installer of mile201, the free community system of the open201miles ecosystem.

*[Deutsch](README_de.md)*

Candidate integration: [shared GUI consumer contract](architecture/GUI-CONSUMER.md)
documents pinned Astro releases, native read-only adapters and open runtime gates.

[![Version](https://img.shields.io/badge/version-0.1.2-blue.svg)](pyproject.toml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue.svg)](https://www.python.org/)
[![CI](https://github.com/open201miles/201miles-adaptive-installer/actions/workflows/ci.yml/badge.svg)](https://github.com/open201miles/201miles-adaptive-installer/actions/workflows/ci.yml)
[![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20Windows%20%7C%20macOS-informational.svg)](https://github.com/open201miles/201miles-adaptive-installer)
[![Code Style: Ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![License MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![LLM Ready](https://img.shields.io/badge/LLM--Ready-llms.txt-orange.svg)](llms.txt)
[![Changelog](https://img.shields.io/badge/changelog-v0.1.2-orange.svg)](CHANGELOG.md)
[![open201miles](https://img.shields.io/badge/open201miles-community%20full%20system-4b5563.svg)](https://github.com/open201miles)
[![open-bricks](https://img.shields.io/badge/open--bricks-ecosystem-0284c7.svg)](https://github.com/open-bricks)

> **Quick Navigation:**
> 1. [What it is](#what-it-is)
> 2. [Where it comes from](#where-it-comes-from)
> 3. [System Architecture](#system-architecture)
> 4. [Installation & Rollback Lifecycle](#installation--rollback-lifecycle)
> 5. [Guarantees](#guarantees)
> 6. [Quickstart & Usage](#quickstart--usage)
> 7. [What is in the repository](#what-is-in-the-repository)
> 8. [Status](#status)
> 9. [Contributing](#contributing)
> 10. [Related Projects](#related-projects)
> 11. [Security Policy](#security-policy)
> 12. [Licence](#licence)
> 13. [LLM Context & Discovery](#llm-context--discovery)

> [!NOTE]
> Machine-readable context for AI agents: [`llms.txt`](llms.txt). Security policy: [`SECURITY.md`](SECURITY.md). Third-party licences: [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md). Changes: [`CHANGELOG.md`](CHANGELOG.md).

> **Source checkout.** See the [quickstart](#quickstart--usage) for command inspection and the
> current public Ring 1 blocker.

---

## What it is

The adaptive installer reads **recipes** — bundle manifests from the public
[`open201miles/201miles-bundles`](https://github.com/open201miles/201miles-bundles) repository — and turns them into a
working local installation. Every component is checked against a SHA-256 pin before anything is
written, placed into an isolated workspace, activated there, and recorded so that the whole
installation can be rolled back exactly.

- **Local-first** — no telemetry. Installations fetch pinned sources, and previews use local Git source-pin checks.
- **Dry-run first** — use `plan` to validate a composition. Placement requires `up --apply`.
- **Fail-closed** — a hash mismatch stops the run before the first write.
- **Reversible** — every change is logged and unwound in reverse order.

The adaptive installer is the open part of the wider mile201 system. Some parts of that system are
private or commercial and are not included in this repository.

---

## Where it comes from

The ecosystem names its layers after water, because the picture explains how the pieces relate:

| Term | What it is |
|---|---|
| **stream / water** | the work itself — data, tasks and results flowing through everything |
| **Bach / Rinnsal** | the grown streams: [mile200](https://github.com/ellmos-ai/bach) (formerly BACH), the original personal full system, and [Rinnsal](https://github.com/ellmos-ai/rinnsal), its lightweight successor |
| **water pipes** | the same water, tamed and modularised — reusable modules and bundles |
| **waterfall** | the declarative source: the recipes and catalogues everything is built from |
| **high sea** | where the streams arrive, beyond mile 200: mile201; the line runs mile200 → Rinnsal → mile201 |
| **open201miles** | the part of the high sea that belongs to everyone; this repository is its adaptive installer |

One rule follows from the picture: restructuring changes the bed, never the water. Moving a
capability from mile200 into modules must keep what it does.

---

## System Architecture

The following diagram illustrates how declarative recipes flow from the upstream waterfall into verifiable, sandboxed, and transactionally rollback-capable local installations:

```mermaid
flowchart TD
    subgraph Declarative["1. Declarative Source (Waterfall)"]
        SKEL["open-ocean.skeleton.v1.json\n(13 Bundles, Pinned Hashes)"]
        RECIPES["Recipe Repository (bundles)\n(Manifests, Catalogues, SHAs)"]
    end

    subgraph Resolver["2. Resolution & Verification Core"]
        RESOLVE["tools/resolve_bundles.py\n(Expand Bundle References)"]
        VERIFY{"Cryptographic Check\n(SHA-256 vs Catalog)"}
        FAIL_CLOSED["Fail-Closed Halt\n(Exit 2, No Disk Writes)"]
    end

    subgraph Staging["3. Staging & Placement"]
        FETCH["tools/fetch_place.py\n(Fail-Closed Module Placement)"]
        SANDBOX["Isolated Target Workspace\n(<workspace>/skills, modules)"]
    end

    subgraph Activation["4. Sandboxed Host Activation"]
        ADAPTER["tools/host_adapters.py\n(Claude Code / Host Adapter)"]
        TX_LOG["ocean-dev.activation-log.json\n(Atomic Transaction Receipt)"]
    end

    subgraph Rollback["5. Transactional Rollback"]
        RB_ENGINE["ocean_dev.py --rollback\n(Strict Reverse-Order Unwind)"]
        CLEAN["Clean State\n(Bit-Exact Restoration)"]
    end

    SKEL --> RESOLVE
    RECIPES --> RESOLVE
    RESOLVE --> VERIFY
    VERIFY -- "Hash Mismatch" --> FAIL_CLOSED
    VERIFY -- "Valid Hashes" --> FETCH
    FETCH --> SANDBOX
    SANDBOX --> ADAPTER
    ADAPTER --> TX_LOG
    TX_LOG --> RB_ENGINE
    RB_ENGINE --> CLEAN

    classDef source fill:#e0f2fe,stroke:#0284c7,stroke-width:2px,color:#0369a1;
    classDef core fill:#fef3c7,stroke:#d97706,stroke-width:2px,color:#92400e;
    classDef stage fill:#ecfdf5,stroke:#059669,stroke-width:2px,color:#065f46;
    classDef safe fill:#f3e8ff,stroke:#9333ea,stroke-width:2px,color:#6b21a8;
    classDef halt fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#991b1b;
    class SKEL,RECIPES source;
    class RESOLVE,VERIFY core;
    class FETCH,SANDBOX stage;
    class ADAPTER,TX_LOG,RB_ENGINE,CLEAN safe;
    class FAIL_CLOSED halt;
```

---

## Installation & Rollback Lifecycle

This diagram shows the developer workflow for a composition with verified sources and pins.
The [public `marker` quickstart](#quickstart--usage) is available; the five Ring 1 member bundles remain blocked.

```mermaid
sequenceDiagram
    autonumber
    actor Operator as Operator / Agent
    participant Dev as tools/ocean_dev.py
    participant Res as tools/resolve_bundles.py
    participant Fetch as tools/fetch_place.py
    participant Host as tools/host_adapters.py
    participant Log as ocean-dev.activation-log.json
    participant Target as Target Workspace

    Note over Operator,Dev: Phase 1: Dry-Run Resolution & Verification
    Operator->>Dev: Preview a supplied composition
    Dev->>Res: Resolve the selected recipes
    Res-->>Dev: flat component plan + SHA pins
    Dev->>Dev: Verify bundle & manifest SHAs
    Dev-->>Operator: Display dry-run plan (Zero disk mutations)

    Note over Operator,Dev: Phase 2: Transactional Apply
    Operator->>Dev: Apply a verified composition with --apply
    Dev->>Res: Verify the selected recipes
    Dev->>Fetch: fetch_place(components, target)
    Fetch->>Target: Write SHA-pinned modules
    Dev->>Host: activate_skill(sandboxed skills)
    Host->>Target: Link skills into isolated directory
    Dev->>Log: Persist atomic JSON receipt (actions in order)
    Dev-->>Operator: Activation successful (Receipt logged)

    Note over Operator,Dev: Phase 3: Transactional Rollback
    Operator->>Dev: python ocean_dev.py --rollback <log>
    Dev->>Log: Load activation log
    Dev->>Host: rollback_activate_skill(reverse order)
    Host->>Target: Unlink skills
    Dev->>Fetch: Remove fetched modules
    Dev-->>Operator: Return the rollback result
```

For `module list`, `module install`, and `module remove`, pass all seven paths explicitly (`--bundles-root`, `--system-manifest`, `--modules-catalog`, `--component-bindings`, `--source-pins`, `--skills-registry`, `--workspace`).

**Optional module actions in the mile201 workspace GUI.** By default the isolated host starts without an installer. To opt in, create a local UTF-8 JSON file writable only by the operator. Replace all three example paths with absolute paths on the host.

```json
{
  "installer": "/absolute/path/to/this/installer/ocean.py",
  "bundles_root": "/absolute/path/to/201miles-bundles",
  "skills_registry": "/absolute/path/to/skills/registry/components.json"
}
```

Use the clean recipe checkout at the repository and commit in `architecture/marker.source-pins.v1.json` and the registry matching its Skills pin. Set `MILE201_MODULE_INSTALLER_CONFIG` to the absolute path of your JSON file in the process launching `ocean.py`, including each start and update that restarts the host. A service needs this setting in its own launch environment. The previous workspace specification cannot enable it. An invalid configuration leaves the host running with module actions disabled. Remove the setting and restart to disable access.

**Optional host settings.** To bind module actions to one workspace, add `"workspace": "/absolute/resolved/workspace"` to the JSON object. A different workspace then starts without module actions. Existing files without this field keep their previous scope. To forward backup receipts or a separate device grant, follow the [operator guide](docs/host-options.md).

On a paired device, open Modules, check the catalog, preview the selected change and confirm it separately. A restart invalidates outstanding previews. Modules required by the installed composition are protected even with a separate installation receipt. Change these through the system update.

Install or remove one catalog module with `ocean module install <catalog-id>` or `ocean module remove <catalog-id>` and the same verified source inputs used by `plan` and `up`. Both commands default to a read-only preview; `--apply` performs the change. Removal requires the matching workspace receipt and preserves foreign or changed content. If Python packages are missing, the CLI output reports `env_required: true`; run `ocean env --apply` separately.

`ocean module list --json` uses the same workspace and source options, without a catalog ID. It returns `{schema, workspace, modules}` under `ellmos.open-ocean.module-list.v1`. It runs the same local source-pin checks as an install preview. The command takes no write lock and performs no fetch or clone of its own; its Git calls run with optional locks and lazy fetch disabled. While a workspace lock is active, the report carries `blocked` with reason `workspace-locked`, because install and remove would stop with exit 6. It skips unresolvable catalog entries individually and includes receipt-backed placements even when the install plan would skip them.

Each row contains the exact `id`, a display `name` when provided, the workspace-relative `target`, and the commit `pin` (`kind` and `value`). The state describes the placement and receipt at the time of the check. Actions still check workspace locks and revalidate before making changes.

| State | Condition | `reason` |
|---|---|---|
| `absent` | Target is missing, the receipt allows installation, and install planning succeeds. A `removed` receipt allows reinstall. | |
| `installed` | The current placement passes the same receipt, content, and Git checks as removal. The receipt pin can be used with `remove --expect-commit`. | |
| `pending` | A valid `removing` receipt exists, even if the target is missing. | `removal-pending` |
| `blocked` | The target is missing and an existing receipt is invalid or foreign. | `invalid-receipt` |
| `modified` | The target and an installation receipt exist, but the removal check fails. This includes legacy receipts without a Git metadata hash. | `placement-verification-failed` |
| `unmanaged` | The target exists and has no valid installation receipt. | `no-installation-receipt` |

Pass `--expect-commit <commit>` to bind either command to a confirmed commit of exactly 40 lowercase hexadecimal characters. Preview checks the resolved source pin for installation and the workspace receipt's pin for removal. Apply repeats the check under the workspace write lock before changing the module or its receipt.

The JSON command result uses `ellmos.open-ocean.module-command.v1`. Its persisted ownership receipt uses the separate `ellmos.open-ocean.module-install-receipt.v1` schema.

| CLI JSON field | Meaning |
|---|---|
| `schema`, `module`, `pin`, `source` | Command schema, catalog ID, operation pin and repository. |
| `expected_commit` | Checked commit on success, or `null` if the option was omitted. On exit 10, this field gives the requested commit and `actual_commit` gives the observed commit (`null` if no valid removal receipt was found). |
| `target`, `action`, `result`, `receipt_path` | Canonical workspace paths and operation outcome. |
| `env_required`, `env_hint`, `changes`, `foreign_content`, `message`, `quarantine_path` | Environment hint, planned/applied changes, preservation details and diagnostics. |

| Exit | `result` | Meaning |
|---:|---|---|
| 0 | `planned`, `noop`, `installed`, `removed` | Preview, no-op or completed operation. |
| 2 | `failed` | Invalid arguments or unknown catalog ID. |
| 3 | `failed` | Source, binding or pin validation failed; local `resolved_source` entries are currently unsupported. |
| 4 | `failed` | An operation failed without a reported preservation decision. |
| 5 | `preserved` | A failed fetch or verification left a checkout for inspection, or foreign content or local Git state was retained. Check `message` for the location. |
| 6 | `blocked` | A workspace lock or active lifecycle start lock was found. |
| 7 | `failed` | Workspace or module path safety check failed. |
| 8 | `preserved` | Removal/rollback could not safely finish; inspect `quarantine_path` or `message`. |
| 9 | `pending` | A removal has a recorded intermediate receipt; inspect `quarantine_path` before retrying. |
| 10 | `failed` | The expected commit could not be confirmed. The operation makes no module changes. |

When `--json` is present, parser errors in `module install` and `module remove` also return the command JSON schema and exit with code 2.

---

## Guarantees

| ID | Invariant | Description | Enforcement Mechanism |
|---|---|---|---|
| `INV-LOCAL-01` | **100% Local-First & Zero-Egress** | All manifest resolution, verification, module placement, and activation run offline without telemetry. | Static analysis test (`test_zero_egress_and_offline_invariants`), pure standard library runtime |
| `INV-TRANS-02` | **Transactional Rollback** | Every mutation in `--apply` is recorded in `ocean-dev.activation-log.json` and unwound in strict reverse order upon `--rollback`. | `ocean_dev.py --rollback`, verified cross-platform on macOS & Windows (`test_ocean_dev.py`) |
| `INV-DRY-03` | **Read-only planning** | `plan` validates the supplied composition. Placement requires `up --apply`. `start`, `down` and Rollback are separate actions. | CLI subcommands and the `--apply` flag |
| `INV-PIN-04` | **Cryptographic SHA-256 Pinning** | Bundle manifests and components must match catalogued hashes; fail-closed on any discrepancy. | `resolve_bundles.py` SHA matching, immediate exit code 2 on mismatch |
| `INV-SAND-05` | **Sandboxed Skill Isolation** | Activations target `<workspace>/skills`, never a live agent's host config (`~/.claude/skills`). | `host_adapters.py` default sandbox check |
| `INV-PRIV-06` | **Non-Elevation (User-Mode)** | Tools run unprivileged in user space without administrator, root, or UAC prompts. | Standard user permissions, zero OS elevation APIs |
| `INV-PLAT-09` | **Cross-platform source tests** | CI checks the source on Linux, Windows and macOS. | CI multi-OS matrix (`windows-latest`, `ubuntu-latest`, `macos-latest`) |
| `INV-SLA-10` | **48h Response & 5-Day Triage SLA** | Security vulnerabilities acknowledged within 48 hours; triage completed within 5 business days. | `SECURITY.md` contract SLA |

The IDs are stable identifiers; numbers 07 and 08 were internal release and parity gates and are
no longer part of the public guarantees.

---

## 📦 Download, Guided Installation & Scaling (`Rinnsal ↔ mile200 ↔ Meer`)

The **201miles adaptive installer** is available as source. Its
[GitHub Releases page](https://github.com/open201miles/201miles-adaptive-installer/releases)
has no published installer. The [quickstart](#quickstart--usage) shows how to inspect the available
commands. The separate [GUI releases](https://github.com/open201miles/201miles-universal-gui/releases)
provide frontend assets for a compatible host.

<details>
<summary>Design plan for a guided installer and scaling</summary>

The following package formats, distribution channels and onboarding stages are design goals.

| Operating System | Primary OS-Native Installer | Optional App Store Channel (Additional Convenience Service) |
|---|---|---|
| **Windows** | **`.exe` / `.msi` Guided Setup** | Microsoft Store (MSIX) |
| **macOS** | **`.dmg` / `.pkg` Universal Installer** (Apple Silicon & Intel) | Mac App Store / Homebrew Cask |
| **Linux** | **`.AppImage` / `.deb` / `.rpm` Installer** | Flathub / Snap |

1. **Guided setup (Hermes-inspired four-stage onboarding):**
   - **Stage 1 — Models, Subscriptions & API Keys:** Connect local models (**Ollama**) and store subscriptions/API keys (**Claude**, **OpenAI/Codex**, **Gemini**, **OpenRouter**, **Ollama Cloud**, **Kimi**) in your local secret store.
   - **Stage 2 — Core System MCPs, Permissions & Authority:** Configure essential system MCPs (**`ellmos-filecommander`**, **`ellmos-controlcenter-mcp`**, `codecommander`, `homebase`) alongside workspace write-scopes (`sandbox | ocean | free`), review policy, and the 5-tier escalation ladder.
   - **Stage 3 — Connectors:** Link messaging channels such as **Telegram**, **WhatsApp**, **Discord**, and **Email**.
   - **Stage 4 — Extent (`Rinnsal ↔ mile200 ↔ Meer`), Plugins, Additional MCPs & Skills:** Choose your module extent and optional plugins, MCPs, and skills.
2. **Component management:** The design calls for adding or removing modules, bundles and skills from the installer or the system GUI.
3. **Historical entry-point branding (`open-ocean` and `bach`):** The entry points keep their old names (wire values `open-ocean` and `bach`, as do the `edition` and `theme` fields), while the brand resolver emits the visible labels `mile201` and `mile201 · mile200`.
   - **Entering via `open-ocean`:** You receive pure **mile201 branding** in the System GUI (`resolve_entry_point_brand("open-ocean")`) — the mile200 branding is completely omitted.
   - **Entering via `bach`:** You receive **mile200 branding**, where **mile201 still stands in the foreground of the GUI**, and mile200 is presented as a curated edition of mile201 (subtitle `mile200 — a curated edition of mile201`, `resolve_entry_point_brand("bach")`).

### Two-Axis mile201 Architecture: Individual Extent vs. Authorization Tiers

- **Axis 1 — Individual Extent (`Rinnsal ↔ mile200 ↔ Meer`):** Public mile201 ships with a balanced standard extent of modules. By deselecting or adding modules and bundles, every user shapes their own mile201:
  - **Rinnsal:** Lightweight minimal extent (e.g., core memory + task kernel).
  - **mile200:** Curated everyday desktop & personal cognitive OS edition with the unified GUI (`ellmos-system-gui`) for local and non-local models.
  - **Meer:** Broadly expanded multi-domain and multi-agent extent with additional specialist bundles.
- **Axis 2 — Authorization & System Tiers (`ocean-installer` · `ocean-dev` · `ocean-admin`):**
  - **`ocean-installer` (Installer Access Tier):** Bound to `ellmos-installer`. The installer fulfills the promise of access to the **available catalog** to the extent the user is authorized — all public modules for standard users, plus non-public/licensed modules for authorized users via cryptographic `capability-grant.v1` grants.
  - **`ocean-dev` (Developer & Diagnostic Tier):** Publicly available developer, audit, test, and build modules (`system-explorer`, `system-auditor`, `system-gap-master`, `ellmos-tests`, `module-gate`), which normal users do not necessarily install by default.
  - **`ocean-admin` (Operator & Cluster Tier):** The maintainer's full multi-host production environment (Mac Studio 24/7 leader, workstations, private/unreleased research and domain modules, `.SYNC`).

</details>

---

## 🧭 Core Governance: Identity & Authority Flow, 3-Cause Documentation Model & Transparent Decision Processing Rules

mile200 and mile201 govern their autonomous behavior through **transparent, inspectable, and user-configurable Decision Processing Rules (`decision_processing_rules`)**. Every authority check, documentation diff classification, and action branch emits a deterministic audit receipt (`decision_rule_trace`).

### 1. Identity, 3-Tier Authority Tunneling & Protection Against the "Authority Desert"

- **Identity vs. Authority:** **Identity** is anchored to your OS account and registered device/channel (secrets stay invisible in your local keyring). **Authority** flows from the user through **Operator Channels** (Console, Telegram, System GUI Chat) down to dispatched subagents and background workers.
- **Nature (Automatic Erosion & Drift) vs. Terraforming (Intentional Change):** Erosion and drift happen naturally through system usage (context compaction, session boundaries, code evolution) — no artificial decay cronjob expires valid decisions. Intentional edits to `DECISIONS.md`, `AKTUELLER-PLAN.md`, `USER.md`, or code are **Terraforming**: old entries are marked `superseded` directly in the source.
- **3-Tier Authority Tunneling & Inward-First Cascade (`tools/escalation_ladder.py`):**
  1. **Tier 1 — Semantic Authority Tunneling (~80% everyday reversible work):** Fast execution within an active Goal/Plan (`authority_ref`, `active_goal_or_plan_id`), preventing unnecessary user prompts (**`error_authority_desert` / Autoritätswüste**).
  2. **Tier 2 — Deterministic Quote-Evidence Tunnel (~15% threshold transitions, `ellmos-authority-evidence`):** Derived from NemoFold's `evidence.py`; verifies in `< 1 ms` (`validate_quote_tunnel_evidence`) whether the `literal_quote` exists **verbatim** and non-`superseded` in the source (`DECISIONS.md`, `transcript.jsonl`, `AKTUELLER-PLAN.md`).
  3. **Tier 3 — Hard Cryptographic & Lock Gates (~5% irreversible/high-risk actions):** Enforced via `lock_status.py` (`LOCK.user.*`), salted security question (`ellmos-installer`), and Ed25519 `capability-grant.v1` grants.

```mermaid
flowchart TD
    classDef userLayer fill:#e0f2fe,stroke:#0284c7,stroke-width:2px,color:#0369a1
    classDef cogLayer fill:#ecfdf5,stroke:#059669,stroke-width:2px,color:#065f46
    classDef tunnelLayer fill:#fef3c7,stroke:#d97706,stroke-width:2px,color:#92400e
    classDef errorLayer fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#991b1b

    subgraph L0["1. Origin: Nature (Drift) vs. Terraforming (Intentional)"]
        U["User in Operator Channel\n(Console, Telegram, GUI Chat)"]:::userLayer
        TF["Terraforming (Intentional Shaping)\nDECISIONS.md, Plan, USER.md, policy-registry"]:::userLayer
        NAT["Nature & Tectonics (Automatic Drift)\nContext compaction, session shifts, time"]
        U -->|"Shapes"| TF
    end

    subgraph L1["2. Cognitive System & 3-Tier Authority Tunneling"]
        COG["Cognitive System + WorkflowHookers\n(Metacognition, Goals, Plans, Skills -> Want to Act)"]:::cogLayer
        T1["Tier 1 (~80% Reversible)\nSemantic Authority Tunneling"]:::tunnelLayer
        T2["Tier 2 (~15% Thresholds)\nDeterministic Quote Tunnel (<1ms Verbatim Check)"]:::tunnelLayer
        T3["Tier 3 (~5% Irreversible)\nHard Gate (LOCK.user / Security Hash / Ed25519)"]:::tunnelLayer
        U --> COG
        TF --> COG
        COG --> T1
        COG --> T2
        COG --> T3
        TF -.->|"Verbatim Match"| T2
        NAT -.->|"Eroded Quote Fails"| T2
    end

    subgraph L2["3. Authority Checker, Inward-First Cascade & Reflection"]
        CHK{"Authority Checker:\nAllowed to Act?"}:::tunnelLayer
        ACT["YES: Do It Immediately"]:::cogLayer
        ASK["NO: Inward-First Cascade\n1. Goal/Context -> 2. DECISIONS/USER.md\n-> 3. Parent Orchestrator -> 4. User Gate"]:::tunnelLayer
        REF["After-Action Reflection & Learning\nPrevents Authority Desert (error_authority_desert)"]:::errorLayer

        T1 --> CHK
        T2 --> CHK
        T3 --> CHK
        CHK -->|"Yes"| ACT
        CHK -->|"No"| ASK
        ASK -->|"Resolved"| ACT
        ACT --> REF
    end
```

### 2. The 3-Cause Documentation Model & Configurable Decision Processing Rules (`config/doc_machine.config.json`)

When automated documentation verification (`ellmos-doc-keeper` + NemoFold claim verification) detects a discrepancy between documentation (`docs/help/*.txt`, `README.md`, `SKILL.md`, GUI `/help`) and measured code reality, it **never blindly overwrites desired architecture**. Instead, `classify_doc_reality_diff()` classifies the diff into **3 deterministic causes**, and `resolve_doc_machine_dispatch()` routes it according to transparent, combinable **Decision Processing Rules**:

| Cause (`classify_doc_reality_diff`) | Meaning | Transparent Action Branches (`selected_branches` — single or combined) |
|---|---|---|
| **1. `unintended_erosion`** *(Unintended Erosion / Drift)* | Documentation states the intended behavior, but code/runtime broke or drifted unintentionally. | **Keep SOLL in doc** + set IST warning + dispatch **`["local_taskplan", "user_notification"]`** (creates P1 repair task for background worker + notifies user; optionally combinable with `local_genie_marblerun` or `gitlab_wishes_come_true`). |
| **2. `planned_terraforming_pending`** *(Planned Terraforming Pending)* | Documentation describes planned target architecture (SOLL) from Roadmap/`DECISIONS.md` not yet finished in code. | Check/adjust existing task or create P2 implementation task via **`["local_taskplan"]`** + cleanly separate **SOLL (with Task ID)** vs. **IST** in documentation. |
| **3. `completed_terraforming_doc_lag`** *(Completed Terraforming, Doc Lag)* | Code was intentionally advanced (verified by commit/PR/`task_status=done`), documentation lags behind. | Execute **`["local_doc_update"]`**: automatically update `.txt` CLI help, `.md` docs, CLI/API references, and translations (`de/en/es/fr/pt/ru/zh/ja/ar/hi/bn`). |

```mermaid
flowchart TD
    classDef probe fill:#fef3c7,stroke:#d97706,stroke-width:2px,color:#92400e
    classDef c1 fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#991b1b
    classDef c2 fill:#e0f2fe,stroke:#0284c7,stroke-width:2px,color:#0369a1
    classDef c3 fill:#ecfdf5,stroke:#059669,stroke-width:2px,color:#065f46

    subgraph S1["1. Claim Verification & 3-Cause Classification"]
        CLAIM["Extract Doc Claims (docs/help/*.txt, README, SKILL.md, GUI /help)\n& Probe Code/CLI/Test Reality"]:::probe
        CLS{"3-Cause Classifier\n(classify_doc_reality_diff)"}:::probe
        U1["Cause 1: Unintended Erosion\n(Code broke / drifted unintentionally)"]:::c1
        U2["Cause 2: Planned Terraforming Pending\n(Doc is SOLL, code not finished yet)"]:::c2
        U3["Cause 3: Completed Terraforming\n(Code intentionally updated, doc lags)"]:::c3
        CLAIM --> CLS
        CLS --> U1
        CLS --> U2
        CLS --> U3
    end

    subgraph S2["2. Transparent & Combinable Decision Processing Rules (config.json)"]
        RULE{"Decision Rule Engine\n(resolve_doc_machine_dispatch)\nBy Cause, Trigger, or Explicit Override"}:::probe
        B1["Branch A: local_taskplan (Default)\nCreate P1/P2 repair or build task in local taskplan\nfor Background Worker (Buddha / Cloud)"]:::c3
        B2["Branch B: local_genie_marblerun\nRun local MarbleRun chain\n(chains/wishes-come-true-local.json)"]:::c2
        B3["Branch C: gitlab_wishes_come_true\nDeveloper feature (wishes_redirect in config.json)\nto local-genie / wishes-come-true"]:::probe
        B4["Branch D: user_notification\nNotify operator via GUI Inbox / Telegram"]:::c1
        B5["Branch E: local_doc_update\nUpdate .txt/.md docs, CLI/API refs & i18n"]:::c3

        U1 --> RULE
        U2 --> RULE
        U3 --> B5
        RULE -->|"Combinable"| B1
        RULE -->|"Combinable"| B2
        RULE -->|"Combinable (ocean-dev)"| B3
        RULE -->|"Combinable"| B4
    end
```


### 3. Boss & Expert Roles in mile201: Dual Routing, Flexible Provider Sockets & the 3-Tab Agent Library (`ellmos.role-socket-catalog.v1`)

In mile201, the proven mile200 **Boss Agents (Coordinators)** and **Domain Experts** are preserved as **provider-independent Roles (`roles[]`)** with **dual routing** and **flexible provider sockets (`model_sockets` via `clutch` + `agents-heart`)**:

- **Dual Routing (`semantic_umbrella_and_persona` + `deterministic_controlcenter_mcp`):**
  - **Semantic Routing:** Umbrella Skills (`projekt-pipeline-umbrella`, `therapie-umbrella`, `selbstmanagement`, etc.) and `semantic-persona-routing` (`persona_router.py`) dynamically select the right coordinator/expert role and skill bundle.
  - **Deterministic Routing:** `ellmos-controlcenter-mcp` (`controlcenter_resolve_semantic_route`, `controlcenter_switch_profile`) resolves routes and profiles deterministically without LLM guesswork.
- **Flexible Provider Sockets (`reasoning_coordinator`, `domain_specialist`, `fast_worker`):** Roles are decoupled from fixed LLM vendors and bind at runtime to **Claude (`claude`)**, **OpenAI/Codex (`codex`)**, **Gemini/Antigravity (`agy`)**, **Kimi (`kimi`)**, **local Ollama (`ollama`)**, or **OpenRouter (`openrouter`)**.
- **3-Tab Agent Library (`/agenten/bibliothek`, `build_full_agent_library_catalog`):** Combines the 6 Coordinator Roles (`ati`, `bueroassistent`, `finanz-assistent`, `gesundheitsassistent`, `persoenlicher-assistent`, `produktivitaet`), 22+ Domain Experts, and **17 explicit module-manifest roles (`roles[]`)** across 9 mile201 repositories (`task-master`, `ticket-master`, `MarbleRun`, `system-auditor`, `compare-race`, `ellmos-installer`, `foerderplaner`, `ai-media-editor`, `clip-storyboard-director`) into Tab 1 (`templates`), Tab 2 (`prompt_agents`), and Tab 3 (`chains`).

```mermaid
flowchart TD
    classDef routeLayer fill:#e0f2fe,stroke:#0284c7,stroke-width:2px,color:#0369a1
    classDef roleLayer fill:#ecfdf5,stroke:#059669,stroke-width:2px,color:#065f46
    classDef socketLayer fill:#fef3c7,stroke:#d97706,stroke-width:2px,color:#92400e

    subgraph R1["1. Dual Routing Layer (Semantic vs. Deterministic)"]
        SEM["Semantic Routing
Umbrella Skills (*-umbrella) + semantic-persona-routing"]:::routeLayer
        DET["Deterministic Routing
ellmos-controlcenter-mcp (resolve_semantic_route / switch_profile)"]:::routeLayer
    end

    subgraph R2["2. mile201 Role & 3-Tab Agent Library (ellmos.agent-library.v1)"]
        COORD["6 Coordinator Roles (formerly BACH Bosses)
ati, bueroassistent, finanz-assistent, gesundheitsassistent, persoenlicher-assistent, produktivitaet"]:::roleLayer
        EXP["22+ Domain Experts & 17 Module Roles (roles[])
tasksolver, ticket-master, ticket-writer, marble-controller, doc-keeper, race-starter, foerderplaner-expert, media-creator, storyboard-director"]:::roleLayer
        SEM --> COORD
        DET --> COORD
        COORD --> EXP
    end

    subgraph R3["3. Flexible Provider Sockets (model_sockets + clutch + agents-heart)"]
        SOCK["Standardized Model Sockets
reasoning_coordinator | domain_specialist | fast_worker"]:::socketLayer
        PROV["Pluggable LLM Providers
Claude | Codex/GPT | Gemini/AGY | Kimi | Local Ollama | OpenRouter"]:::socketLayer
        COORD --> SOCK
        EXP --> SOCK
        SOCK --> PROV
    end
```

---

## Installed module help

From the installer directory, run `python -m tools.workspace_docs --workspace PATH` to check the local index. Add `--write` to create or refresh `mile201-modules.generated.md` in the workspace. Exit code 0 means the file matches the observations. Code 2 means it is missing, differs or could not be verified.

Set `MILE201_DOC_REFRESH=1` on a regular `ocean start` invocation to opt into the same maintenance under the existing start lock, including reuse of a healthy service. Use `--json` to see the `documentation` result. The default behavior is unchanged. Manual edits cause a `conflict` and are preserved. Keep personal notes separately.

The table covers the last installation receipt, including the system, bundles, module revisions and readable German and English README files. The last column checks the `languages`, `docs.readme` and `docs.doc_de` declarations separately. Packaged GUI releases are listed as archives. Translation quality and live module health need separate checks. No module source is modified or data transmitted.

## Quickstart & Usage

Use Python 3.10+ to inspect the source checkout. Receipt verification in `ocean inspect` also
requires `cryptography>=41`.

The public `marker` bundle from [`open201miles/201miles-bundles`](https://github.com/open201miles/201miles-bundles) is the available public route. The five bundles listed as Ring 1 members in [`architecture/open-ocean.skeleton.v1.json`](architecture/open-ocean.skeleton.v1.json) remain blocked: their manifests are described here as private drafts, and their hashes differ from the pins. `marker` is not listed as a Ring 1 member in that skeleton.

Python 3.12 and Git are required for this route. Run all commands in the directory of this repository. First get the recipe and the skills registry next to it, at exactly the commits named in [`architecture/marker.source-pins.v1.json`](architecture/marker.source-pins.v1.json):

```bash
git clone https://github.com/open201miles/201miles-bundles.git ../bundles
git -C ../bundles checkout 2de670d3e79f63b298ee70b1dfadef2e287f25d0
git clone https://github.com/open201miles/skills.git ../skills
git -C ../skills checkout dccfdd8a8f82979ee730ac968438f4f2b1bd1209
```

Download the [GUI archive v0.2.49](https://github.com/open201miles/201miles-universal-gui/releases/download/v0.2.49/ellmos-system-gui-0.2.49-201e5b2d9a32.zip) into the same parent directory. Then check the plan; it writes nothing. In PowerShell, replace each `\` at the end of a line with a backtick:

```bash
python ocean.py plan --bundles-root ../bundles \
  --system-manifest ../bundles/marker/system.v1.json \
  --modules-catalog ../bundles/marker/modules.catalog.json \
  --component-bindings ../bundles/marker/component-bindings.json \
  --skills-registry ../skills/registry/components.json \
  --source-pins architecture/marker.source-pins.v1.json \
  --gui-archive ../ellmos-system-gui-0.2.49-201e5b2d9a32.zip \
  --gui-source-commit 201e5b2d9a32abeee1ad7cee2b5bdc59ffe6bd05 \
  --gui-archive-sha256 0693a4ee052e176907e9de9ceafeb118fc8195eb74ea209384674eef8fea22d5 \
  --workspace ../mile201-workspace
```

The plan also says how many required components `up` still has to download.
`plan --json` lists known gaps under `transaction.preflight.blocking_required_components`.
Planning does not contact Git remotes. `planned` means the pin is declared and its reachability is unchecked.
During apply the installer fetches new Git sources into temporary storage. A failed required fetch stops the run before placement or activation. Missing optional sources are reported separately (`optional_unavailable` in the transaction).

For a fresh workspace use `plan` → `up --apply --place-only` → `env --apply` → `start`. Keep the same `--workspace` throughout.
Repeat the plan command with `up` in place of `plan` and add `--apply --place-only`. Use `--port` to change the default 8810.
This verifies the placement and saves the installation receipt without launching the runtime. In JSON, the runtime status is `not-started`.
Without `--place-only`, `up --apply` also tries to start the service. Exit code 4 can indicate missing Python packages.
Check the actual message before continuing. Both downloads can take several minutes.

The commands below use the server profile. To add the optional tray, see the [desktop profile](docs/desktop-tray.md)
before choosing the system manifest and the Python lock.

**Roles.** Use `marker/system.roles.v1.json` and `marker/python-roles.txt` for the
local assignment controller and model selector. Enable them for a single workspace
with the [operator settings](docs/host-options.md). To include the tray as well, use
`marker/system.full.v1.json` with the full lock for your platform. The dedicated
[PingPong profile](docs/pingpong-role.md) uses `marker/system.roles-pingpong.v1.json`
and the same roles lock. This is the only profile that adds the template.
The local documentation check verifies its two Markdown files separately from
the modules. It never includes a prompt in the index. Read the expected SHA-256
of the selected lock from `marker/source-provenance.json` in the pinned checkout.
The example below uses the server lock.

```bash
python ocean.py env --workspace ../mile201-workspace --lock ../bundles/marker/python-lock.txt \
  --lock-sha256 5c5dfaf0799678f1c58bf44229c1219fdf5ee0daa38f358e7e3343ff9ffaf167 --apply
python ocean.py env --workspace ../mile201-workspace --lock ../bundles/marker/python-lock.txt \
  --lock-sha256 5c5dfaf0799678f1c58bf44229c1219fdf5ee0daa38f358e7e3343ff9ffaf167 --verify
python ocean.py start --workspace ../mile201-workspace
```

`start` prints the address of the GUI. A new browser has to be signed in once. Run this in a terminal, open the page it names and enter the code there. The code is valid for 10 minutes:

```bash
python ocean.py pair --workspace ../mile201-workspace
```

The chat in the GUI needs a local model. Name it once when you start; the choice is saved in the workspace and applies to
every later start. Without `--chat-base-url`, Ollama at `http://127.0.0.1:11434/v1` is used; only local addresses are accepted.
If mile201 is already running, stop it with `ocean down` before you choose another model:

```bash
python ocean.py start --workspace <workspace> --chat-model <model-name>
```

To move an existing workspace to another recipe, use `ocean update`. Check out the new recipe, then run it with the
options of `plan`, the same `--workspace`, and the new lock if you created the environment with `ocean env`:

```bash
python ocean.py update <options of plan, with the new recipe> \
  --lock ../bundles/marker/python-lock.txt --lock-sha256 <sha256 of the new lock>
```

Without `--apply` it only lists the modules that would change. With `--apply` it downloads and checks the new version while
the old one keeps running, stops the host, switches, rebuilds the Python environment and starts the new version on the same
port. The database, paired devices, tasks and `mile201.chat.json` stay. If a step fails, the old version with its data runs
again and the command exits with code 4. After an interrupted update, the next `ocean start`, `ocean up` or
`ocean update --apply` completes it if the new version had been started and still starts; otherwise it restores the old
version. Changed or foreign content in `modules/` stops the update before anything changes.

Everything the update replaces stays in `<workspace>/.mile201-updates`, and you can delete it: the old version with a copy of
the database in `.previous-generations`, and data written by a new version that was taken back in `discarded-state-…`.

`plan`, `up` and `update` require `--bundles-root`, `--system-manifest`, `--modules-catalog`, `--skills-registry`, `--source-pins` and `--workspace`. `plan` also accepts `--component-bindings`, `--gui-archive`, `--gui-source-commit`, `--gui-archive-sha256` and `--json`; `up` accepts those options plus `--host`, `--port`, `--apply`, `--policy-registry`, `--lock-cache` and `--health-timeout`. See the subcommand help for details.

The public `marker` source-pin contract includes the LF-normalized SHA-256 of `marker/modules.catalog.json` at the pinned recipe commit. When updating that recipe, run `python -m tools.source_pins --contract architecture/marker.source-pins.v1.json --repin ../bundles ../skills/registry/components.json --write` with a clean bundles checkout at the new commit. The command reads the catalog from the Git commit. Contracts with mutable catalogs may omit the digest. In that case, `up` and `module install|remove` display a warning.

The command-line entry point of mile201 is still called `ocean` (`ocean.py`, `tools/ocean_*.py`);
commands, file names and module IDs keep their old names until the planned rename of commands.

`ocean up` records component placements but installs no Python packages. On a fresh machine, run `ocean up --apply --place-only` first,
then create `<workspace>/pyenv` with `ocean env --apply`, and finally run `ocean start`. The mile201 host needs FastAPI,
Pydantic and Uvicorn in the interpreter it starts with. `ocean env` builds the environment from a hash-locked requirements
file (`name==version --hash=sha256:<hex>` per package, flat for your platform) and refuses any lock whose SHA-256 differs from
the one you pass. `--apply` also builds wheels from resolved Python module checkouts with a `pyproject.toml` and installs
them offline into the same environment; a required module without an installable `pyproject.toml` is an error (only archive
components such as the GUI distribution are exempt). It only shows the plan unless you add `--apply`; `--apply` is the one step that
downloads packages (wheels only,
every file checked against the lock; `--wheelhouse <dir>` installs from a local folder without network). `--verify` re-checks an
existing environment against the lock by names and versions, module placement commits, built-wheel hashes, distribution metadata,
and the installed bytes for files in each recorded wheel. A missing, differing or unlocked distribution is a deviation, and
so is a name installed twice (pip, setuptools and wheel may be present without being locked; they are compared only if the lock
lists them). It does not check `.pth` files, extra files outside the recorded wheel payload, or the `RECORD` file itself (a change to `RECORD` alone goes unnoticed). Once the environment has a valid
receipt, `ocean up` and `ocean start` use its interpreter. They check only that receipt; the installed packages and the lock they
came from are compared by `--verify` alone. The lock must use LF line endings, with no other line separator that pip would
split on, and pip reads only a canonical copy built from its parsed entries.

```bash
git clone https://github.com/open201miles/201miles-adaptive-installer.git
cd 201miles-adaptive-installer
python ocean.py --help
python ocean.py plan --help
python ocean.py up --help
python ocean.py env --help
python ocean.py status --help
python ocean.py down --help
python tools/ocean_dev.py --help
```

The public CLI uses `plan` to check a supplied composition and `up --apply` to place and start
a verified composition in an explicit workspace. `env --apply` then installs the Python modules
of the recorded placements. `start`, `status` and `down` manage that workspace's runtime. `down` stops the runtime and keeps its files and data.
The separate `tools/ocean_dev.py --rollback LOG` operation uses an activation receipt to reverse
recorded changes. The public CLI has no general uninstall or guided onboarding command.

`update` moves an existing mile201 workspace to another recipe and keeps its data. See the [CLI reference](docs/api/cli-reference.md) for the
commands in the public source.


For a fresh `marker` workspace, `up --apply --place-only` records the verified component placements. Run `env --apply` after that state exists,
then use `ocean start`. If an earlier `env --apply` created an environment with an empty or stale module receipt, the later
`env --apply` rebuilds that owned environment from the current lock and placements. Repeating it with the same lock and composition
verifies the existing environment without rewriting it.

Run `python ocean.py --help` and the subcommand help for all arguments. Passwords are prompted
without echo and never passed as process arguments (`--password-stdin` for automation).

---

## What is in the repository

```
ocean.py                        user-facing lifecycle CLI (20 commands: plan/env/up/update/module/start/status/stack-status/inspect/gui/authority/task/tasks/agents/sessions/chat/console/pair/user/down)
tools/
  ocean_dev.py                  single entry point: Resolve -> Verify -> Fetch/Place -> Activate,
                                dry-run by default, --apply for real writes, --rollback
  resolve_bundles.py            bundle refs -> flat, hash-checked component plan
  project_workflows.py          S8 skills-/workflow-projection into SKILLS.md/MODULES.md/TOOLCHAINS.md
  check_doc_loop_contract.py    documentation-loop contract and evidence-chain checker
  check_plugin_activation_contract.py  plugin-activation contract and activation-record checker
  fetch_place.py                SHA-pinned, fail-closed module placement
  host_adapters.py              vendor-neutral skill activation and rollback (Claude Code as reference)
  source_pins.py                source-provenance verification before Resolve/Fetch
  ocean_lifecycle.py            plan/up/status/down/user lifecycle
  runtime_supervisor.py         authenticated loopback supervisor
architecture/
  open-ocean.skeleton.v1.json   the recipes this system consumes, pinned by hash
  INSTALLER-TARGET.md           installer contract and invariants
  OCEAN-INSPECT.md              read-only inspection adapter
  OCEAN-DOC-LOOP.md             documentation-loop contract (states, evidence, rules)
  PLUGIN-ACTIVATION.md          plugin-activation contract (states, evidence, rules)
  BACH-EXTRACTION-ROADMAP.md, bach-*.json
                                contracts for moving BACH capabilities into modules
tests/                          offline test suite
```

The skeleton **references** recipes; no manifest is copied here, so this repository never drifts
from the recipe source.

---

## Status

The first hybrid resource seam is available as the packaged `ocean_resources` API and
`python -m ocean_resources` JSON manifest. Its explicit `fixture-demo` command exercises
compute → checkpoint/exit → chat → resumed compute in own temporary state. Real adapters
remain HOLD; no production queue, model or mile200 state is changed. See the
[resource arbiter contract](architecture/RESOURCE-ARBITER.md) for writer, measurement,
compatibility and rollout gates.

The [general pipeline observer](architecture/PIPELINE-HOST.md) covers research, services,
media and builds with original executor pointers. `python -m ocean_resources host` measures
RAM, pressure and disk read-only; `catalog` and `shadow` inspect explicit pipeline projections.
Central heavy/recurring preference respects host capability and headroom. Observations and
routing proposals never authorize starts or replace native queues.

The optional [native capacity port](architecture/PIPELINE-CAPACITY.md) measures CPU-counter
deltas and subtracts explicit RAM, CPU and disk reserves. `capacity` emits a read-only
candidate or HOLD; it does not qualify workload profiles or grant starts. The
[owned process executor](architecture/PIPELINE-EXECUTOR.md) provides the separate
application-verified checkpoint/exit/resume lifecycle for explicitly configured children.

The [host focus controller](architecture/PIPELINE-CONTROLLER.md) adds explicit polling,
safe interactive handoff, idle return, background runtime and scoped operator overrides
over those same ports. Native executors retain their jobs; production admission and
service activation remain separate acceptance steps.

Explicitly configured [reviewed workload profiles](architecture/PIPELINE-PROFILES.md)
bind a CPU process allocation to pinned measurement/policy bytes and the exact
command, host and architecture. `profiles` validates those inputs read-only.
An expired policy blocks new starts while preserving checkpoint and safe return.

The optional [shared host transport](architecture/PIPELINE-TRANSPORT.md) connects
separate native `HostClient` processes to one explicitly started `HostService`.
Scoped client tokens and writer-session fencing preserve the existing admission
and lifecycle rules. Installation does not start or configure a host service.

- The CI matrix covers the CLI and transaction code on Windows, Linux and macOS.
- A verified installation from public recipes, OS-native installer packages and store distribution
  remain open. See the [quickstart](#quickstart--usage) for the current recipe blocker.
- The repository has Git tags. Its [Releases page](https://github.com/open201miles/201miles-adaptive-installer/releases)
  has no published installer. See [`CHANGELOG.md`](CHANGELOG.md) for source changes.

---

## Contributing

Issues and pull requests are welcome. Before opening a PR, run the offline checks:

```bash
pytest -ra -v
ruff check .
python -m compileall -q .
```

GitHub Actions checks all tests not marked slow across Linux, Windows, and macOS with Python 3.10–3.13. Pull requests run there only on Linux and Windows, because few macOS runners are available; the maintainers check them on their own Mac (commit status `schleuse/mac`), and `main` runs on all three. In every OS/Python cell, a plan job collects the complete tests/test_python_packages.py module and deterministically partitions its exact test IDs into six non-empty shards. Each shard independently re-collects the module and checks exact ID equality plus the run, attempt, commit, module and pyproject hashes, OS, Python, and pytest version before running its assigned IDs. Missing or mismatched plans fail closed. Shard jobs keep the 30-minute limit and are capped at 12 concurrent hosted runners; the fast job excludes exactly that module. The existing `tests` check waits for every plan and shard job and fails if any is unsuccessful or cancelled, preserving the existing branch protection check. The existing slow integration suite remains a separate job on Ubuntu and macOS (Python 3.12); on Windows only the slow cold-start test of the workspace Python environment (`tests/test_ocean_pyenv.py`) runs, once, in the fast matrix (Python 3.12, shard 0). Ruff and bytecode compilation run in the fast matrix job.

The suite (360 tests passed, 297 skipped; skips are gated on optional pinned checkouts and the OS — measured on Windows, 2026-10-04) runs without network access. Documentation is kept in English and
German side by side (`README.md` / `README_de.md`, `CHANGELOG.md` / `CHANGELOG_de.md`); please
update both. Security issues go through the channel below, not public issues.

---

## Related Projects

| Repository | Role |
|---|---|
| [`open201miles/201miles-bundles`](https://github.com/open201miles/201miles-bundles) | Recipe layer: bundle manifests and catalogues consumed here |
| [`ellmos-ai/bach`](https://github.com/ellmos-ai/bach) | mile200 (formerly BACH), the original full system the adaptive installer grows out of |
| [`ellmos-ai/rinnsal`](https://github.com/ellmos-ai/rinnsal) | Lightweight local-first agent infrastructure |
| [`open201miles/coma`](https://github.com/open201miles/coma) | Optional COMA session fallback for role startup when the unified-gui console and task-master are unavailable. |
| [`open201miles/policy-registry`](https://github.com/open201miles/policy-registry) | Machine-readable policies, governance rules, and system gates |
| [`open201miles/system-explorer`](https://github.com/open201miles/system-explorer) | System-wide inspection; provider behind `ocean inspect` |
| [`open201miles/sqlite-transit-sync`](https://github.com/open201miles/sqlite-transit-sync) | Conflict-free SQLite state replication |
| [`open201miles/decision-clicker`](https://github.com/open201miles/decision-clicker) | Human-in-the-loop decision routing |
| [`open201miles/memoryhooker`](https://github.com/open201miles/memoryhooker) | Agent session context and memory hooks |
| [`open201miles/workflowhooker`](https://github.com/open201miles/workflowhooker) | Agent workflow lifecycle hooks |
| [`open201miles/filecommander-mcp`](https://github.com/open201miles/filecommander-mcp) | Local filesystem MCP server |
| [`open201miles/codecommander-mcp`](https://github.com/open201miles/codecommander-mcp) | Code analysis and refactoring MCP server |
| [`open201miles/controlcenter-mcp`](https://github.com/open201miles/controlcenter-mcp) | Agent tool routing and profile MCP server |
| [`dev-bricks/DevCenter`](https://github.com/dev-bricks/DevCenter) | Modular developer tooling and workspace launcher |
| [`dev-bricks/CodeBox`](https://github.com/dev-bricks/CodeBox) | Sandbox and snippet management |
| [`file-bricks/ExplorerPro`](https://github.com/file-bricks/ExplorerPro) | File management and directory synchronisation GUI |
| [`doc-bricks/CleanMarkdown`](https://github.com/doc-bricks/CleanMarkdown) | Markdown sanitisation and link validation |

---

## Security Policy

Security and data integrity are governed by [`SECURITY.md`](SECURITY.md):
- **48-Hour Response SLA**: All vulnerability reports acknowledged within 48 hours.
- **5-Business-Day Triage Goal**: Detailed impact analysis and mitigation timeline within 5 working days.
- **Official Security Contacts**:
  - `kontakt@lukas-geiger-ai.de`
- **Advisory Channel**: [GitHub Security Advisories](https://github.com/open201miles/201miles-adaptive-installer/security/advisories)

---

## Licence

Licensed under the permissive **MIT License** ([`LICENSE`](LICENSE)).
Third-party development dependencies and their licenses are inventoried in [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md).

---

## Existing Python environment package transactions

`tools/python_packages.py` is part of the existing mile201 transaction engine. It operates on an
existing physical PEP405 environment and does not bootstrap a venv or adopt a provider. The
operator selects trusted profiles through `OCEAN_PYTHON_PROFILES_ROOT`; requests bind only
`profile_id`, the profile's raw SHA-256, pinned wheel inputs and declared entry points.
The target and artifact root come from that profile. The derived venv installation scheme
is reported separately from isolated interpreter measurements; site hooks are not imported.

The package planner checks offline wheel closure, installed ownership, reverse dependencies
and beforestate. Apply consumes frozen, hash-verified wheel bytes. Verification reads physical
distribution metadata, RECORD, provenance and entry points without importing package code.
File, archive, JSON and process-output captures have explicit bounds and reject special files
or identity drift. Existing editable/legacy distributions and incomplete/shared ownership
fail closed; conversion of a native editable environment needs a separate plan.

The standalone CLI and the consuming Installer use the same venv-wide mutex around the whole
mutation and journal finalization. The Installer consumes verified original core exports in
process rather than creating another engine. POSIX pip inherits the same locked file
description, keeping exclusion after controller death. On Windows 10+, the writer belongs to
a kill-on-close job at process creation, before primary-thread resume. Unsupported kernel
facilities fail closed; no unsecured process-launch fallback is used for package writers.

`--inspect-python-package-recovery` captures the current plan/journal/profile/executor/target
bindings. `--reconcile-python-packages` may finalize a complete measured afterstate without
pip replay. Partial apply or interrupted rollback needs a fresh recovery CAS and the calling
Installer's existing externally signed rollback grant. Unknown paths remain a repair gate.
Planning evidence, source review and synthetic QA are separate from native apply, approval,
grants and runtime acceptance. Installer bootstrap and service switching are separate scopes.

## LLM Context & Discovery

For AI coding agents and automated discovery, a machine-readable summary and command index is
maintained in [`llms.txt`](llms.txt).

## Portable agent starter files

`starters/windows/` ships START, SYSTEM-AUDITOR, TICKET-MASTER, PINGPONG and MULTI-BOT `.bat` files; `starters/posix/` ships their shell equivalents. The wheel includes them in `share/open-ocean/starters/`. They delegate to the existing TASKPLAN Startcenter and module role contracts. Install the reviewed TASKPLAN version with Startcenter and the optional role modules first. These files set no personal paths, accounts, models or trusted automation. They do not register or start background jobs during installation. Run START to choose a role. PingPong requires an explicit sync root/own slot and supports its verified Codex/Claude adapters; MULTI-BOT uses the public githubbot-core package. For previews pass `--dry-run --provider codex`; missing modules produce an installation hint.


## Package Tests & Deterministic Sharding

To keep every CI matrix cell well below the 20-minute job timeout (`#2195`, `#3494`, `#3495`), the test suite uses stateless deterministic sharding (`K = 4`):

```text
shard(nodeid) = int(sha256(nodeid)[:8], 16) % K
```

Reproduce any shard locally:

```bash
python -m pytest -q -m "not slow" --shard-index=0 --shard-count=4
```
