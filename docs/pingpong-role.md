# PingPong as an additional mile201 role template

The verified recipe must declare the optional component `skill:pingpong`. Select the non-default `roles-pingpong` profile explicitly in the system manifest. The default profile and all profiles without this selection exclude the skill. Any Task-Master role remains independent.

## First installation

1. Use the matching installer, bound sources and a dedicated Git checkout of `https://github.com/open201miles/skills` at the commit in `skills_registry.uri`. Pass its `registry/components.json` to `--skills-registry`. A standalone registry copy is insufficient. The installer Python needs PyYAML from the GUI extra.
2. Run `ocean plan` with the usual recipe arguments and `--system-manifest` for the selected profile. Check the source, revision and target. Use the same arguments with `ocean up --apply`, adding `--place-only` to leave the host stopped.
3. Check `plan.transaction` in `ocean.install.json`. The role needs exactly one activation, a verified registry and a `detail.role_binding` entry. Only `SKILL.md` and `SKILL.en.md` belong under `skills/pingpong`. Template `skill:pingpong:pingpong` grants no tool access and starts no service.

## Use the role and check the status

Open **Your agents**, then **Roles**. Select **Installed skill roles** and open the template with the identifier `skill:pingpong:pingpong` as a draft. The Task-Master role can have the same name. Check the source before saving. A public catalog entry alone does not provide an installed role.

**Status checks are off by default**, including in the `roles-pingpong` profile. A check requires separate [host configuration](https://github.com/open201miles/mile201/blob/fb1d81279067db5e8abf924a555ec8320a6eb854/README.md#check-pingpong-status-once) via `MILE201_PINGPONG_READER_CONFIG` for the paired device and the current profile and role versions. You can still use the role without a status check.

For an authorized check, open the agent profile and select **Prepare PingPong check** to review the offer. Only **Read once** checks for a pending call. The result excludes message content. If the offer expires or the assignment changes, verify the source and request a new offer. The installer does not set up automatic polling.

## Changes and recovery

For existing installations use `ocean update` with the desired target profile and matching sources. Review the preview without `--apply` first. For changes, the JSON field `skill_change` shows the previous and next commits and the required selection. Repeat the same command with `--apply` and the matching confirmation.

| Desired state | Selection |
| --- | --- |
| Add or change revision | Profile `roles-pingpong` and `--skill-selection pingpong` |
| Keep unchanged | Profile `roles-pingpong` at the same commit |
| Remove | Profile without the skill and `--skill-selection none` |

Check for `updated`. A `rolled-back` result means the previous version is running again. After interruption, `ocean start --workspace …` processes the journal. Edits, extra files or redirects in the managed folder block the switch. Back up the files and establish ownership before proceeding. Never remove the journal manually. Neighboring skills remain intact. Role selection and action approval are separate steps.
