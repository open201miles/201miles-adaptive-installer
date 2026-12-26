# Checking a workspace Python environment

[Deutsch](python-dependency-check_de.md) · [Host options](host-options.md)

Use the lock for the selected Python version, platform and profile. Include every required runtime dependency with an exact version and SHA-256, including indirect dependencies of locally built modules. A desktop profile can require additional packages. For an offline installation, supply the matching wheels with `--wheelhouse`.

After checking locked versions and module receipts, `ocean env --apply` and `ocean env --verify` run `pip check` in the workspace interpreter. The check reads installed metadata locally and does not install or download packages. A preview or normal health check does not run it. An old receipt alone cannot establish that the check passed. Run `--verify` explicitly before relying on an existing environment.

If the check fails, the command returns exit code 4. A failed verification leaves the previous receipt untouched. A failed new build is discarded, and the installer attempts to restore the previous environment during a module rebuild. For a retained environment, use its interpreter with `-I -B -m pip --isolated --disable-pip-version-check --no-input check` for local diagnosis. Keep that output private. Correct the lock and wheelhouse together, then stage the update with the matching recipe. Do not repair a managed environment with individual package installs.

The offline regression tests in `tests/test_ocean_pyenv.py` cover complete synthetic server and desktop profiles, an incompatible indirect dependency, an omitted dependency even when its wheel is present, and rollback when a module adds an unmet requirement. The check covers declared dependencies. Verify the selected role or desktop feature separately.
