# 201miles-adaptive-installer — HTTP-API & Modul-Referenz (automatisch generiert, #2556)

- **Schema:** `ellmos.api-cli-reference.v1`
- **HTTP-Routen:** `3`
- **Gebundene mile201-Module:** `11`
- **Manifest-SHA256:** `a5e37aea564a3210501b86be4f15cbef345ac86e3b25260abb53a9fb8acf08d6`

## 1. HTTP-API-Routen (`tools/gui_bridge.py` & `tools/gui_server.py`)

| Methode | Pfad | Quelle |
|---|---|---|
| `GET` | `/api/gui/capabilities` | `tools/gui_server.py` |
| `GET` | `/api/gui/kit-manifest` | `tools/gui_server.py` |
| `GET` | `/health` | `tools/gui_server.py` |

## 2. Kanonische 11 mile201-Modul-Bindungen (`tools/ocean_stack_bridge.py`)

| Modul-ID | Python-Modul | Gebunden |
|---|---|---|
| `agent-library` | `tools.agent_library` | `ja` |
| `capability-views` | `tools.capability_views` | `ja` |
| `doc-keeper` | `doc_keeper.extractor` | `ja` |
| `ellmos-worker` | `tools.worker_worktree_policy` | `ja` |
| `escalation-ladder` | `tools.escalation_ladder` | `ja` |
| `governance-bridge` | `tools.governance_bridge` | `ja` |
| `learning-loop` | `tools.learning_loop` | `ja` |
| `ocean-resources` | `ocean_resources.ram_distributor` | `ja` |
| `persona-routing` | `tools.persona_routing` | `ja` |
| `review-policy` | `tools.task_result_review_policy` | `ja` |
| `task-master` | `taskplan.lease` | `ja` |
