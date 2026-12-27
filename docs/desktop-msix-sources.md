# Review Windows package sources before building

[Deutsch](desktop-msix-sources_de.md) · [Package inputs](desktop-public-runtime.md)

Run this offline check from the reviewed installer checkout before Cargo or `tools.desktop_msix_inputs`. Use Python 3.12, Git and trusted local clones with HTTPS GitHub origins. The bundles clone must already contain both recipe commits. The GUI clone must contain both GUI commits, be at the pinned shell commit and have no worktree changes, ignored build output or extra files. Use the actual GUI release ZIP.

```powershell
$inputs = @("--gui", "C:\review\shell", "--bundles", "C:\review\bundles",
            "--gui-archive", "C:\review\gui.zip")
python -m tools.desktop_msix_sources @inputs --inspect
if ($LASTEXITCODE -ne 3) { throw "Source inspection failed" }
```

Inspection emits JSON with `matches_review=false` and exits 3. Stop and review the following evidence independently.

- `packaging/windows-store/desktop-msix-pins.v1.json` selects the Windows shell, embedded Python and MSIX recipe. Compare the shell commit, Tauri tree, Cargo feature and version with the intended Windows build. Review `shell_matches_gui_tree` for native changes since the web release.
- Review `selection` for both `msix_recipe` and `marker`. `system_sha256` covers the Git blob at `marker/system.v1.json`, and `bundle_hash` covers the canonical content of `manifests/bundles/marker/bundle.v1.json`. Current recipes explicitly select `server` as both profile and default. `legacy` denotes earlier recipes without profile selection and with an unchanged `full` profile. Obtain a fresh independent review digest after introducing profile selection.
- Compare `excluded` and `modules`. Tray, Agents Heart, Clutch and the standalone PingPong skill must stay outside the server selection. Task-Master may still provide its own PingPong template. Verification also checks bindings for excluded modules. Only selected modules participate in downloads, wheel builds and role export. The GUI is checked separately.
- The MSIX recipe supplies the host, module bindings and Python lock. Its internal GUI entry is informational for this build. Compare `different_modules` to the regular installer recipe from `architecture/marker.source-pins.v1.json`. Check the actual repository and revision of each changed module, especially mile201.
- `architecture/gui-consumer.v1.json` selects the packaged GUI. Check its version, commit, ZIP and distribution manifest digests against the intended release and both recipe declarations. The verifier checks ZIP contents in memory. Different source histories require explicit review. Inconsistent claims for the same GUI commit or ZIP fail.

Record the reviewed `sha256` separately with the installer revision, reasons for differences and reviewer decision. The digest covers the sorted, compact JSON of `sources`. Never feed inspection output automatically into the check. Supply the independently approved value through `REVIEWED_MSIX_SHA256` and repeat immediately before building on unchanged inputs.

```powershell
if ($env:REVIEWED_MSIX_SHA256 -notmatch '^[a-f0-9]{64}$') { throw "Missing review" }
python -m tools.desktop_msix_sources @inputs --expected-sha256 $env:REVIEWED_MSIX_SHA256
if ($LASTEXITCODE -ne 0) { throw "Source review mismatch" }
```

Only exit 0 matches the reviewed sources. A mismatch or missing input blocks the build procedure. This manual check leaves CI and pins unchanged. It covers Git objects and GUI bytes. The external Skills registry, module checkout integrity, Python archive bytes, compiled EXE, package identity, signing, installation, updates and WACK need their own checks. Verify the resulting shell hash in the inventory. Keep the approved inputs isolated through staging.
