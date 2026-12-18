# Compatibility

| GPU | Game | Platform | Evidence |
| --- | --- | --- | --- |
| Intel 8086:7d55 | Death Stranding 2 | Epic Flatpak + UMU-Proton | Tested in prior research setup only. New environment-only adapter unverified |
| Intel 8086:7d55 | Native XeSS-FG titles | Steam native + Proton | Experimental command wrapper |
| Intel 8086:7d55 | Native XeSS-FG titles | Steam Flatpak | Untested sandbox and nested runtime |
| Intel 8086:7d55 | Native XeSS-FG titles | UMU / Wine + vkd3d-proton | Experimental executable adapters |
| Intel 8086:7d55 | Native XeSS-FG titles | Heroic / Lutris | Untested foreground wrapper |
| Other Intel or non-Intel IDs | Any | Any | Detection only. Live launch refused without an accessible target |

Use a single target GPU. On hybrid systems a matching render node does not guarantee game device selection. Verify the renderer separately. Prefer a disposable offline prefix, avoid anti-cheat, and never distribute game assets.

Reserve Tested for a documented launch with exact hardware, game and platform. Include the launcher revision, render device, driver evidence, return status, manual visual check and rollback result.
