> SimPool fork (2026-12-25). See [changes and credits](NOTICE) and [SimPool setup](../../README.md).

# ArkRogue

ArkRogue runs individual game battles in a standalone Player on Windows x64. It supports theme 6. Built around fixed input conditions (squad, operator stats, relics, and starting state), it is intended for exploring and verifying low-spec clear setups, strategy reviews, and execution margins on individual stages. Start the Player once with `serve`, then use `start` to run successive stages from the same theme in the same window, either manually or in read-only observation mode.

[中文](README.md) · [Web UI](docs/guide/web-ui.md) · [Two-battle walkthrough](docs/guide/getting-started.md) · [Client compatibility](docs/guide/client-compatibility.md) · [Battle configuration](docs/guide/battle-spec.md) · [Documentation](docs/README.md)

> [!NOTE]
> **Isolation and Safety Boundaries**
> - **Read-only client access**: Reads local PC game client files and Windows registry key preferences strictly read-only, without modifying the official client directory.
> - **No official process or memory access**: Runs single battles offline in a standalone Player process; never injects into, attaches to, or reads/writes any running official game process or memory.
> - **No account or server interaction**: Requires no game login, never connects to official game servers, and never reads, writes, or affects official account progress.
> - **Data isolation**: Extracted material copies, caches, and battle records are written solely to this project's separate state directory.

## Use the browser UI

ArkRogue includes a zero-dependency local browser UI for visually selecting stages, operator stats, squads, relics, and theme options, with live validation, resident session controls, and standard JSON import/export.

Install the Microsoft Visual C++ x64 runtime and let your local PC game client finish its hot update. Extract the [Windows x64 portable package](https://github.com/seeastar/arkrogue/releases/tag/v0.1.0-alpha.3), run `./arkrogue.cmd setup` once, then double-click `arkrogue-ui.cmd` or run `./arkrogue.cmd ui` to open the interface in your browser. See [Browser Web UI](docs/guide/web-ui.md) for details.



## Start a resident session

If you prefer using the CLI directly, open PowerShell in the extracted package directory and run these commands in order:

~~~powershell
./arkrogue.cmd setup
./arkrogue.cmd serve --detach
./arkrogue.cmd session status --json
~~~

By default, `setup` checks common installation paths for the supported distribution channels. If you already use a custom `--state` directory, keep using it for every command. Note the Player PID in the `listening` event. Once `state_name` reads `EnvironmentReady`, submit the first battle:

~~~powershell
./arkrogue.cmd start examples/rogue6-normal.json
./arkrogue.cmd session status --json
~~~

When the state is `Running`, play in the standalone window. After the battle ends and the state returns to `EnvironmentReady`, use `start` with another configuration to switch stages. Use `./arkrogue.cmd session quit` when done. For a single battle without a resident session, use `./arkrogue.cmd run examples/rogue6-normal.json` instead, with no resident session open.

## Discover parameters and build a setup

Use `./arkrogue.cmd catalog topics` to list available themes, then `./arkrogue.cmd catalog topic --json` to see the theme schema, field descriptions, and extension catalogs. Theme 6 provides `catalog exploration` for exploration settings and `catalog scraps` for scraps. You can omit `--topic` when only one theme is available.

~~~powershell
./arkrogue.cmd catalog stages --query 猎犬病原
./arkrogue.cmd catalog stage ro6_n_1_2
./arkrogue.cmd catalog operators --query 维什戴尔
./arkrogue.cmd catalog relics
./arkrogue.cmd catalog squads
./arkrogue.cmd draft --stage ro6_n_1_2 --op 维什戴尔:3 --out battle.json --validate
./arkrogue.cmd validate battle.json
~~~

After looking up your choices, use `draft` to generate and validate a setup. Run `validate` again after editing `battle.json` to review the effective setup. [Battle configuration](docs/guide/battle-spec.md) · [CLI reference](docs/guide/cli.md)

## Connect your own tools

- [Local UI integration](docs/integration/automation.md#自己做上层-ui): a desktop app or a local backend for a web UI can call the CLI to explore the catalog, validate a setup, start a battle, and display its state.
- [Install the AI Skill](docs/integration/automation.md#安装-ai-skill) to draft a setup using your catalog. For example: “Prepare and validate `ro6_n_1_2` with Wiš’adel (维什戴尔) using skill 3. Ask about missing details that affect the battle. Do not start it.”
- [Experimental battle timelines](docs/development/battle-axis.md) verify authored deployment sequences separately from a resident session.

The CLI is available as `arkrogue` or `arkr`. It also accepts a frozen `arkrogue-battle-input-v1` document. It does not simulate an entire IS run, support story stages or other game modes, or ship a standalone desktop app (the built-in UI is served in a local browser). [Player API](docs/integration/protocol-v1.md) · [Specification schema](schemas/cli/battle-spec.schema.json) · [Architecture](ARCHITECTURE.md)

## Building from source

The build requires Python 3.12, Windows x64 MSVC, the Windows SDK and MinHook 1.3.4. The LZ4AK decoder also requires the Rust Windows MSVC toolchain.

~~~powershell
python -m pip install --no-deps -r src/arkrogue/release/requirements.lock
python -m pip install --no-deps -e .
powershell.exe -NoProfile -File ./src/arkrogue/player/native/build.ps1 -MinHookDir "<minhook-1.3.4 directory>"
powershell.exe -NoProfile -File ./src/arkrogue/materials/formats/build_lz4ak.ps1
python -m arkrogue catalog topics
~~~

You can omit `-MinHookDir` if the MinHook source is in the default directory, `.local/installation/minhook/minhook-1.3.4`. In the portable package, use `dependencies/sources/minhook-1.3.4`. The default output is `.local/installation/player/ArkRoguePlayer.exe`. Use `-Python` and `-OutputDir` to select a Python interpreter and output directory. See the [build instructions](docs/development/build-and-release.md) for assembling the portable package and preparing the dependencies for reading local game data.

## License and Disclaimer

Project code is licensed under **AGPL-3.0-or-later** with an additional permission under section 7. See [LICENSE](LICENSE), [NOTICE](NOTICE), and [THIRD_PARTY.md](THIRD_PARTY.md).

ArkRogue is a free, unofficial community research tool. Its maintainers do not operate it commercially. This component focuses on testing individual battles under fixed conditions. It does not reproduce an entire run or replace the game client.

This repository and its releases contain no game client files, game assets, or data snapshots. Use only a lawfully obtained client and do not distribute locally extracted game data. This project's license covers only its own code and grants no rights in the game or Unity; any commercial use or activity involving game content that violates rights holders' terms is solely the responsibility of the user. Rights holders with removal or compliance requests may contact the maintainers via [GitHub Issues](https://github.com/seeastar/arkrogue/issues) or the channels listed in [NOTICE](NOTICE).
