# PingPong as an additional mile201 role template

The verified recipe must declare the optional component `skill:pingpong`. Select the non-default `roles-pingpong` profile explicitly in the system manifest. The default profile and all profiles without this selection exclude the skill. Any Task-Master role remains independent.

## First installation

1. Use the matching installer, bound sources and a dedicated Git checkout of `https://github.com/open201miles/skills` at the commit in `skills_registry.uri`. Pass its `registry/components.json` to `--skills-registry`. A standalone registry copy is insufficient. The installer Python needs PyYAML from the GUI extra.
2. Run `ocean plan` with the usual recipe arguments and `--system-manifest` for the selected profile. Check the source, revision and target. Use the same arguments with `ocean up --apply`, adding `--place-only` to leave the host stopped.
3. Check `plan.transaction` in `ocean.install.json`. The role needs exactly one activation, a verified registry and a `detail.role_binding` entry. Only `SKILL.md` and `SKILL.en.md` belong under `skills/pingpong`. Template `skill:pingpong:pingpong` grants no tool access and starts no service.

## Changes and recovery

For existing installations use `ocean update` with the desired target profile and matching sources. Review the preview without `--apply` first. For changes, the JSON field `skill_change` shows the previous and next commits and the required selection. Repeat the same command with `--apply` and the matching confirmation.

| Desired state | Selection |
| --- | --- |
| Add or change revision | Profile `roles-pingpong` and `--skill-selection pingpong` |
| Keep unchanged | Profile `roles-pingpong` at the same commit |
| Remove | Profile without the skill and `--skill-selection none` |

Check for `updated`. A `rolled-back` result means the previous version is running again. After interruption, `ocean start --workspace …` processes the journal. Edits, extra files or redirects in the managed folder block the switch. Back up the files and establish ownership before proceeding. Never remove the journal manually. Neighboring skills remain intact. Role selection and action approval are separate steps.
