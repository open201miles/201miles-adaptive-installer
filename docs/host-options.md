# Local host options

[Deutsch](host-options_de.md) · [Installation](../README.md)

A source installation of mile201 starts with an isolated environment. To pass a setting through the adaptive installer, select the exact workspace and the groups you need. The same selection must be present in the process that runs an update or restart. An already running host keeps its original settings until it stops.

## Show backup status

The following example assumes a running snapshot service. Set the resolved paths to your own workspace and receipt directory. Run from the installer checkout.

```sh
export MILE201_OPERATOR_WORKSPACE="$(cd ../mile201-workspace && pwd -P)"
export MILE201_OPERATOR_FEATURES=backups
export MILE201_BACKUP_DIR="$(cd ../backups/daily && pwd -P)"
export MILE201_BACKUP_DATABASES=mile201.db,mile201.scheduler.db
python ocean.py start --workspace "$MILE201_OPERATOR_WORKSPACE" --json
```

Open Maintenance on a paired device. The host checks the existing heartbeat files and snapshot metadata. The backup service remains responsible for creating and checking copies. Omit the list to check only `mile201.db`. Use a comma-separated list of up to 16 distinct sibling database names including `mile201.db`. Missing or outdated receipts must be checked at the backup service.

## Select features independently

`MILE201_OPERATOR_FEATURES` takes comma-separated names, for example `backups,roles`. The workspace value must exactly match the resolved absolute path. A different workspace or an absent selection receives none of these settings. Invalid selections or incomplete groups at the selected path can prevent a new launch. The operator values travel in the process environment. The launch file records only the selected names.

| Group | Settings | Scope |
|---|---|---|
| `backups` | `MILE201_BACKUP_DIR` and optional `MILE201_BACKUP_DATABASES` | Local receipt directory and database names |
| `roles` | `MILE201_ROLE_DISPATCH` | `host` uses the built-in controller. Select `installed` only with verified, installed agents-heart and clutch providers. The host blocks dispatch if they cannot serve the role. |
| `counts` | `MILE201_COUNTS_DEVICE_ID` | Approved device for counts |
| `personal` | `MILE201_PERSONAL_DEVICE_ID` | Approved device for contacts and subscriptions |
| `tax` | `MILE201_TAX_DEVICE_ID` and `MILE201_TAX_PROFILE` | Approved device and selected tax profile |
| `finance` | `MILE201_FINANCE_DEVICE_ID` and `MILE201_FINANCE_SNAPSHOT_SHA256` | Approved device and exact verified snapshot |

Each grant needs a separate operator decision. Use a paired device ID of 32 lowercase hexadecimal characters. Never put a pairing code, token or key in these fields. A finance digest contains 64 lowercase hexadecimal characters and refers to the verified database image. A change to that image requires a new check. The host still checks permissions, local data and runtime support.

To revoke a group, remove its name and its values from the service environment and restart the host. Module actions use their [own configuration](../README.md). To maintain the local documentation index, set `MILE201_DOC_REFRESH=1` on normal start calls.
