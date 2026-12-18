# Changelog

Most notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.8.0] - 2026-12-17

### Added
- UI skins you watch now install into your EverQuest folder's `uifiles`. Opt out in settings. If a skin ships with a Lua script, it'll be placed where you expect: your MQ's `lua` folder.
- Better EverQuest folder detection.
- Friendlier to Level 1 members, offering maps and UIs.
- TUI: Every tab and setting now includes help text. CTRL+P -> Keys

### Changed
- Resources that depend on MQ are skipped when MacroQuest.exe isn't found.

### Fixed
- Very Vanilla reinstalls when MacroQuest.exe has gone missing.
- One failed navmesh download no longer stops the rest.

## [1.7.2] - 2026-11-12

### Changed
- Our Python install instructions now recommend `uv`, and pipx users have an updated command. h/t wreck
- Deprecated the use of "server" when referring to clients in all commands.

### Fixed
- A crash on `redfetch client` and the `--client` option due to a loosely pinned dependency

## [1.7.1] - 2026-10-04

### Added
- The "Project Lazarus EasyFind zone connection override" is used when Lazarus is the active server. h/t Algar
- On the RoF2 client, "Ignore Zone Connection Data" is set in EasyFind after each update.

## [1.7.0] - 2026-09-02

### Added
- Navmeshes for emu RoF2, if you like them thank derple for making the repo
- New (to redfetch) emu servers: EQMight, E9 Profusion, and Clumsy's World

### Fixed
- The wizards no longer accept a drive root for the configuration directory. 
- If a drive root was already saved as the configuration directory, setup asks for a new one.

## [1.6.9] - 2026-08-26

### Added
- `redfetch agent` prints instructions for your automaton, for those who prefer no ui at all.
- `redfetch server add <name> --eqpath <folder>` adds an emu server from the command line. `redfetch server --help` for more options.
- `redfetch config <path>` shows the current setting.

### Changed
- Opting out of a resource in settings.local.toml will now avoid updating even if watched.
- `AUTO_RUN_VVMQ` is now `"ask"` (default), `"always"`, or `"never"` instead of unset/true/false. Existing settings migrate.
- EMU is now labeled RoF2, both values work in CLI.

### Fixed
- Piping `redfetch` output on Windows no longer crashes on emoji in the help text.

## [1.6.0] - 2026-08-15

### Changed
- redfetch now refers to Live/Test/Emu as clients, e.g. `redfetch client live`, after the MacroQuest client type you're using. Previous commands still work.
- The "Very Vanilla MQ" button in the shortcuts tab (or `redfetch run mq`) will also run your configured post-update programs. 

### Added
- Multiple Emu-RoF2 server support. Emu players keep multiple copies of EverQuest, and redfetch will now support map updates and more for each copy. You can add servers from the TUI or CLI, e.g. `redfetch server lazarus`. Selecting "Any emu server" in the TUI or `redfetch server none` will return you to the previous functionality, a plain one-EQ-folder setup.
- The MeshGenerator shortcut from the TUI or `redfetch run meshgen` will seed the config with your current EQ & MQ path, if no previous config exists.

### Fixed
- First-run setup and uninstall could crash when encountering some çhä̶rä̶cté̶rs. 
- The standalone .exe uninstaller now works when redfetch.exe sits in a path with spaces.
- CLI prompts could hang forever if a previous app had set raw input mode in the terminal.

## [1.5.0] - 2026-07-21

### Added
- Background updates triggered on each launch of "Very Vanilla MQ", so you no longer have to see redfetch. Run MacroQuest directly. Credit: all the TUI haters

### Changed
- Navigation meshes now download by default instead of prompting. Opt out in settings. (`PROTECTED_FILES_BY_RESOURCE` still protects your custom meshes)

### Fixed
- pip/pipx in-app updates fixed on windows

## [1.4.4] - 2026-07-18

### Fixed
- A rejected OAuth token will no longer assume you're level 1.

## [1.4.3] - 2026-07-06

### Added
- A failed install will attempt to repair itself, rather than closing immediately.

## [1.4.2] - 2026-07-06

### Fixed
- The update button wouldn't launch MQ if eqbcs.exe was running.

## [1.4.1] - 2026-07-05

### Changed
- The update button once again doubles as a *launch MQ* button, even when no update occurs.

### Added
- `redfetch run` and `redfetch open` CLI commands act as shortcuts, for example `redfetch run eqgame` will start EQgame.exe, `redfetch open eqhost` will open the eqhost.txt file, etc. These mirror the TUI shortcuts.

## [1.4.0] - 2026-07-05

### Changed
- You can now update while playing. Updates take effect the next time you start Very Vanilla MQ.

### Added
- New logic for restarting VVMQ after an update. redfetch will never touch EQ nor unload MQ.

### Removed
- The "Close MQ pre-update" setting and TUI toggle.

## [1.3.0] - 2026-06-26

### Added
- `--server` on `update` and `download`: use a different server for one run.
- TUI: "Also start post-update" — launch EQBCS, MySEQ, or a custom program after a successful update. ([#18](https://github.com/RedGuides/redfetch/issues/18))
- Staff picks: Ninjadvloot.inc is now on LIVE/TEST/EMU.

### Changed
- Config paths that contain `eqgame.exe` are allowed with a warning instead of being blocked outright. ([#22](https://github.com/RedGuides/redfetch/issues/22))
- TUI: "Close MQ pre-update" and "Start MQ post-update" are now No / Ask / Yes toggles, so you can pick the prompt-each-time ("Ask") behavior from the UI instead of only on/off.
- Only settings you've actually changed are written to `settings.local.toml`, keeping the file tidy.

### Fixed
- Licensed resources will now download even if you have duplicates. ([#24](https://github.com/RedGuides/redfetch/issues/24))
- Update checks notice when a resource's subfolder changes.
- Fixed "RecursionError" on startup by rolling back a dependency.

## [1.2.0] - 2026-04-05

### Added
- Custom category directories: override where `lua`, `macros`, or `plugins` install via `CATEGORY_PATHS` in `settings.local.toml`.
- Clearer messages for users on why certain resources are skipped or blocked.

### Changed
- Rewrote the sync pipeline with separate discovery, planning, and execution stages.

## [1.1.2] - 2026-02-16

### Fixed
- Fixed a crash when starting the RG web interface.

## [1.1.1] - 2026-02-15

### Fixed
- Resources will re-download if you change their path.

## [1.1.0] - 2026-02-13

### Added
- Windows: optional Desktop shortcut, toggle it in the TUI settings.
- Staff picks: Scriber, Bazaar/Auction Helper, and Skill Skillup are now on LIVE/TEST/EMU.

### Fixed
- Staff picks: Buttonmaster was pointing at the deleted beta resource, giving everyone a 404 log line each run.

## [1.0.0] - 2026-02-02

### Added
- Staff picks: curated resources for LIVE/TEST/EMU. Turn it off if you don't care what we like.

### Changed
- Authentication now uses OAuth2, though you can still use an API key if you prefer.

### Fixed
- `publish`: `--message` can be a file path. If it’s a Keep a Changelog file, we'll use the matching version entry; otherwise the file contents are posted. Empty messages are skipped.
- Corrected maps directory handling for special resources. Sorry for the bad maps dirs all this time! Please delete the old ones from your EQ directory.

## [0.9.4] - 2025-12-01

### Added
- Navmesh support, thanks to wired420/mqmesh.com

## [0.9.3] - 2025-11-29

### Changed
- Linux installs will default to the user config folder for settings, and the user data folder for downloads.

### Fixed
- EQ Path will now display in the TUI.

## [0.9.2] - 2025-11-26

### Added
- TUI: Search log, progress bar. ([#12](https://github.com/RedGuides/redfetch/issues/12))
- Handling for uv install/uninstall.

### Changed
- Refactored the TUI and moved some buttons around.

### Fixed
- Fixed cache deletion on uninstall.
- Maps not going to the right place with myseq checked. ([#11](https://github.com/RedGuides/redfetch/issues/11))

## [0.9.1] - 2025-11-21

### Fixed
- Add legacy handling for `--push`, which is now `publish`.

## [0.9.0] - 2025-11-21

### Added
- A new command line interface, but legacy commands still work. See the resource overview or `redfetch help` for details.

### Changed
- Refactored just about everything to be async/await, which makes updates much faster.

## [0.8.0] - 2025-10-27

### Added
- One big resource manifest for update checks, which improves speed 
- MD5 verification of downloads for reliability

### Fixed
- Fixed Unicode display issues. ([#13](https://github.com/RedGuides/redfetch/issues/13))
- Fixed MySEQ shortcut. ([#14](https://github.com/RedGuides/redfetch/issues/14))
- Fixed plugin download behavior on Test/Emulator servers. ([#9](https://github.com/RedGuides/redfetch/issues/9))

## [0.7.0] - 2025-01-18

### Added
- TUI: Directory pickers can now change drive letters.

## [0.6.4] - 2024-12-21

### Changed
- Prompt to create the custom config directory if it doesn't exist.

## [0.6.3] - 2024-12-03

### Changed
- Detect if you installed redfetch via pipx and use that method to update.

## [0.6.0] - 2024-11-26

### Added
- TUI: Added server-select to Fetch tab.
- TUI: Added a unique default theme for each server type.

### Changed
- Resource names (as well as IDs) are now displayed when updating.
- TUI: EverQuest directory validation
- TUI: Check for presence of files for shortcuts
- TUI: The setting being changed will now appear in the log.
- TUI: Removed some emojis and colors that were especially ugly in Win10's conhost (cmd prompt).
- TUI: Uninstall confirmation.

### Fixed
- MQ will now terminate prior to unload. 

## [0.5.0] - 2024-11-22

### Added
- A bit of flair for initial setup.
- Detect directories from RedGuides Launcher.
- Detect EverQuest directory.  
- Added "themes" to the TUI. You can keep different themes for Live, Test, and Emulator. 
- Auto unload & close MacroQuest before update. 

### Changed
- Uninstall now removes settings and cache and logs the user out.
- Changed appearance to fit with the new theme system.

### Fixed
- true/false settings now work when set from the command line
- opting out of special resources no longer requires a restart
- A few fixes for linux (tested on ubuntu)

## [0.3.7] - 2024-10-29

### CHANGED
- Another README.md change.

## [0.3.6] - 2024-10-29

### Added
- Added a README.md.

### Changed
- Standardized name as `redfetch`

## [0.3.5] - 2024-10-28

### Changed
- And again, added a better check for pasting on Windows.

## [0.3.4] - 2024-10-28

### Changed
- Added a better check for pasting on Windows.

## [0.3.3] - 2024-10-28

### Changed
- Removed suggestion for users to paste dirs when running under conhost (cmd.exe)

## [0.3.2] - 2024-10-27

### Changed
- Update check will no longer trigger in CI environment.

## [0.3.1] - 2024-10-27

### Fixed
- Confirming a fix of the update check.

## [0.2.9] - 2024-10-27

### Added
- Added error handling to push commands, mostly for github actions pipeline.

## [0.2.8] - 2024-10-27

### Added
- Final pipeline test part 3. I hope it works.

## [0.2.7] - 2024-10-27

### Added
- Final pipeline test part 2. I hope it works.

## [0.2.6] - 2024-10-27

### Added
- Final pipeline test part 1. I hope it works.