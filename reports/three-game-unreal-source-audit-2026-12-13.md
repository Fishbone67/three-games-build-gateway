# Three-Game Unreal Source Audit

Audit date: 2026-12-13 (UTC)
Scope: read-only GitHub repository tree, project descriptor, selected configuration files, and existing Actions workflow definitions. No game repository was modified. No Unreal Editor build, Blueprint compile, Cook, packaging, or gameplay test was performed.

## Executive summary

| Project | Engine association | C++ files (.cpp + .h) | Tracked .uasset/.umap | Content directory | Initial finding |
|---|---:|---:|---:|---|---|
| Shiguang Home | UE 5.9 | 34 (16 + 18) | 0 | Absent | C++ systems exist, but no tracked Unreal content/map assets. Default maps point to the engine template. |
| Jiuxiao | UE 5.4 | 48 (23 + 25) | 0 | Placeholder folders only | C++ gameplay systems and docs exist; Content folders contain README placeholders, no Unreal assets/maps. Default maps point to the engine template. |
| Mistbound: The Lost Isles | UE 5.9 | 29 (14 + 15) | 0 | Absent | C++ gameplay systems exist, but no tracked Unreal content/map assets. Config points to a StartingIsle map that is not present in the repository tree. |

## Project-specific findings

### Shiguang Home — `Fishbone67/shiguang-home`

- `ShiguangHome.uproject` declares EngineAssociation `5.9`, runtime module `ShiguangHome`, and editor module `ShiguangHomeEditor`.
- Source tree contains 16 .cpp and 18 .h files covering building, camera, character, furniture, interaction, inventory, resources, save system, and shop.
- No `Content/` directory and no tracked `.uasset` or `.umap` files were found.
- `Config/DefaultEngine.ini` sets both GameDefaultMap and EditorStartupMap to `/Engine/Maps/Templates/Template_Default.Template_Default`, not a project-owned playable level.
- Existing CI includes a headless Linux C++ compile workflow and an engine-asset packaging workflow.
- The `engine-relay` release currently contains 23 numbered chunks and 7 `engine-lean.tar.zst.part-*` assets. Presence is confirmed; full archive integrity and reproducible extraction were not independently tested in this audit.
- Latest observed compile workflow run on main: run `49009745991`, conclusion `failure`. Older runs include successes; do not treat the latest failure as proof the code cannot compile.

**Priority:** create/commit the first project-owned playable forest/lake map and required assets; then rerun the UE 5.9 compile workflow and validate in the actual editor.

### Jiuxiao — `Fishbone67/jiuxiao`

- `Jiuxiao.uproject` declares EngineAssociation `5.4`, runtime module `Jiuxiao`, and enabled EnhancedInput, Niagara, and ModelingToolsEditorMode plugins.
- Source tree contains 23 .cpp and 25 .h files covering combat, interaction, five-elements systems, quests, save, UI, and world logic.
- `Content/` exists, but its current subfolders (Audio, Characters, Cinematics, Environment, Maps, Materials, UI, VFX, World) contain README placeholders only. No tracked Unreal assets or maps were found.
- `Config/DefaultEngine.ini` currently uses the engine template as GameDefaultMap and EditorStartupMap. The intended Greenwood Realm map is only mentioned in comments as awaiting creation.
- Existing workflows include a headless compile check and static verification; a test plan and setup documentation are present.
- Latest observed compile run on main: `48563309353`, conclusion `failure`. Latest observed static verification run: `48563309144`, conclusion `failure`. Earlier runs for both workflows include successes.
- The current project config explicitly notes that the Lumen/Nanite rendering configuration is not verified on real hardware.

**Priority:** create the first valid Greenwood Realm map and its minimum required assets, then rerun static verification and UE 5.4 compile separately. Preserve the existing world-scale decision until the 12 km vs 18 km discrepancy is resolved explicitly.

### Mistbound: The Lost Isles — `Fishbone67/mistbound-lost-isles`

- `MistboundLostIsles.uproject` declares EngineAssociation `5.9`, runtime module `MistboundLostIsles`, and enabled EnhancedInput.
- Source tree contains 14 .cpp and 15 .h files covering character, combat, enemies, interaction, inventory, quests, save, and day/night cycle.
- No `Content/` directory and no tracked `.uasset` or `.umap` files were found.
- **Configuration mismatch:** `Config/DefaultEngine.ini` points both GameDefaultMap and EditorStartupMap to `/Game/Maps/StartingIsle.StartingIsle`, but no corresponding map asset is present in the checked-in repository tree. This is a concrete first-open/editor startup blocker unless the map is supplied externally.
- The repository also contains a browser prototype; it is not a substitute for Unreal map/assets or a playable UE5 build.
- Latest observed compile workflow run on main: `48564642395`, conclusion `failure`. Earlier runs include successes.

**Priority:** create and commit the actual StartingIsle map and minimum required content, or deliberately change the configured map to a valid committed project map. Do not silently substitute the engine template as a final fix.

## Cross-project CI and validation notes

- The existing compile workflows are Linux headless C++ builds. They do not establish Blueprint compilation, asset loading, shader compilation, map validity in the editor, Cook, Windows packaging, or gameplay correctness.
- The current audit gateway's new source-audit worker is read-only and manual-triggered. It has not yet been dispatched because the PR is still unmerged.
- A separate PR validation workflow has run successfully: GitHub Actions run `49035666395`; YAML parsing and the source-audit safety checks passed.
- The gateway PR remains open and unmerged. This report does not authorize or perform a merge.

## Recommended order of work

1. Mistbound: resolve the missing StartingIsle map reference and create the minimum valid UE5.9 map/content.
2. Shiguang: create the first project-owned playable forest/lake level and baseline assets.
3. Jiuxiao: create Greenwood Realm map/content and confirm the intended world scale before expanding the level.
4. For each project, run C++ compile, then editor/map/asset validation, then Cook/package, then a documented gameplay smoke test. Record each result separately.

## Evidence boundary

This report is based on the current main-branch Git trees and the selected files named above, plus the visible GitHub Actions run metadata and engine-relay release asset listing. It is a repository inventory, not a complete audit of untracked local files, external asset storage, or runtime behavior.
