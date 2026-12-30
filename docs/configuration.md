### Configuration Reference

This document describes all configuration options for the PyPowsybl MCP server.

---

#### Environment variables (`.env`)

Write the template to `.env` with `pypowsybl-mcp --env-template > .env` (its source is
`pypowsybl_mcp/config/env.template`) in the directory you start the server from (it is also found in a parent
directory), and fill in the values. All variables are optional unless marked **required**.

##### Server

| Variable             | Default     | Description                                                                                                                       |
|----------------------|-------------|-----------------------------------------------------------------------------------------------------------------------------------|
| `MCP_PORT`           | `9992`      | TCP port the MCP server listens on.                                                                                               |
| `MCP_PUBLIC_ADDRESS` | local IP address | Address embedded in the download URLs returned by tools: a host (`MCP_PORT` is added), a host with its port, or a full URL, used as it is (`https://pypowsybl-mcp.mydomain.com`). Must be reachable from the LLM's environment. |
| `MCP_VERIFY_SSL`     | `false`     | Enable (`true`/`yes`/`1`/`on`/`enabled`) or disable (`false`/`no`/`0`/`off`/`disabled`) TLS certificate verification globally for HTTPS downloads (e.g. in `load_network_from_url`). Any other value is treated as disabled and logged as a warning. |
| `DOWNLOAD_LINK_EXPIRY_SECONDS` | `3600` | Lifetime in seconds of the download links returned by the tools (exported networks, diagrams, generated scripts). |
| `MCP_AUTH_TOKEN`     | *(unset)*   | Secret token protecting the admin tools (`set_session_id`, `duplicate_session`) and the admin HTTP API (`/admin/sessions`, and `/admin/creation-coverage` of the grid-extension plugin; see [Monitoring](monitoring.md)). If unset, both are disabled. |
| `LOG_DIR`            | `logs`      | Directory of the log files, written in addition to stderr. Relative paths are resolved against the working directory. `access.log` holds the HTTP request lines of uvicorn; `pypowsybl_mcp.log` holds everything else: the server's own messages, uvicorn's startup, shutdown and errors, the MCP SDK and the powsybl (Java) logs. `pypowsybl_mcp.log` starts with the server's own messages logged while it started (the first 1000 at `LOG_LEVEL` or above); what libraries log before that only reaches stderr. Each line carries the UTC offset, and the MCP session when logged during a tool call (on a session's first call, from the moment its id is created). Each file is rotated every 10 MB and the rotated files are compressed (`.log.gz`); for each, the current file and the 10 most recent rotated ones are kept. Empty disables file logging; an unwritable directory is logged as a warning and the server keeps logging to stderr only. |
| `LOG_LEVEL`          | `INFO`      | Minimum level logged, to stderr (from the start of the process) and to the log files (uvicorn included): `TRACE`, `DEBUG`, `INFO`, `SUCCESS`, `WARNING`, `ERROR` or `CRITICAL` (case does not matter). An invalid value is logged as a warning and `INFO` is used. |
| `LOG_FORMAT`         | `text`      | Format of the log files: `text`, or `json` for one JSON object per line (loguru's serialized records, with the session id under `record.extra.session_id`), for log collection tools. stderr stays text. An invalid value is logged as a warning and `text` is used. |
| `CGMES_BOUNDARY_SETS_DIR` | *(unset)* | Directory of the CGMES boundary sets the server offers to `load_network_from_url` / `load_network_from_file` (`boundary_set` argument). Each entry is one set, named after it: a directory of boundary profiles or a `.zip` of them (a lone `.xml` is not read by PowSyBl). `get_import_options` lists them. Unset: no set is offered, and clients pass `boundary_url` or ship the boundary profiles in the CGMES archive. |
| `MCP_DISABLED_PLUGINS` | *(unset)* | Comma-separated entry-point names of installed plugins not to load, e.g. `grid_extension` to turn off the element creation and removal tools (see [Plugins](plugins.md)). |
| `MCP_CREATION_ONLINE_ENUM_CHECK` | `true` | With the grid extension active, also compare the creation profiles' accepted values with the powsybl-core enums of the bundled version at startup, in the background. Reads the sources from GitHub; only reports, on `/admin/creation-coverage` (see [upgrading_pypowsybl.md](upgrading_pypowsybl.md)). Set to `false` for an offline deployment, which otherwise just logs a warning. |

##### LLM / OpenAI

| Variable               | Default   | Description                                                                       |
|------------------------|-----------|-----------------------------------------------------------------------------------|
| `OPENAI_API_KEY`       | *(unset)* | API key for the OpenAI-compatible endpoint. Required by `generate_python_script`. |
| `OPENAI_BASE_URL`      | *(unset)* | Base URL of the OpenAI-compatible endpoint (leave empty for api.openai.com).      |
| `OPENAI_DEFAULT_MODEL` | `gpt-5.1` | Model name used by the code-generation agent (e.g. `gpt-4.1-mini`).               |
| `AI_TIMEOUT`           | `90`      | Timeout in seconds for the code generation of `generate_python_script`.           |

##### Docker

| Variable                | Default   | Description                                                                 |
|-------------------------|-----------|-----------------------------------------------------------------------------|
| `HOST_UID`              | `1000`    | UID of the host user; used to set correct ownership on mounted volumes.     |
| `HOST_GID`              | `1000`    | GID of the host user; same purpose.                                         |
| `NO_PROXY` / `no_proxy` | *(unset)* | Passed through to the container to avoid proxy issues on internal networks. |
| `CHECK_CREATION_ENUMS`  | `true`    | Build argument: check the creation profiles' accepted values against powsybl-core while building the image, failing it on an unreviewed value. Needs GitHub; `false` for an offline build. |
| `GRAALVM_OPTIONS`       | `-Xmx16g` | Options of pypowsybl's Java runtime, here its maximum heap; see [Java memory](#java-memory-graalvm_options). |

##### Java memory (`GRAALVM_OPTIONS`)

pypowsybl runs Java code compiled with GraalVM, whose maximum heap is set by `GRAALVM_OPTIONS`. Raise it if a large
grid fails with `Garbage-collected heap size exceeded`, and keep it below the memory of the machine or container.

- **Docker**: the image sets `-Xmx16g`. Override it in `.env` (docker compose) or with
  `docker run -e GRAALVM_OPTIONS=-Xmx8g ...`.
- **Local**: unset by default; pypowsybl then derives the maximum from the machine's memory. Set it in the shell, not
  in `.env`, which is read after pypowsybl has started its Java runtime:

  ```bash
  GRAALVM_OPTIONS=-Xmx8g pypowsybl-mcp
  ```

See pypowsybl's
[advanced parameters](https://github.com/powsybl/pypowsybl/blob/main/docs/user_guide/advanced_parameters.rst) for the
other options.

---

#### Load flow parameters (`pypowsybl_mcp/config/LF_default_parameters.toml`)

These are the default load flow parameters loaded at server startup. They can be overridden per session with
`update_loadflow_params` and reset with `restore_default_loadflow_param`.

The server checks this file before it starts and refuses to start, naming the file and the faulty entry, if it holds
an unknown `voltage_init_mode`, `balance_type`, `component_mode` or `connected_component_mode`, a key that is not a
load flow parameter, a value of the wrong type, a provider that is not installed, or parameters that provider rejects.
Provider warnings (see below) are only logged.

Any other `pypowsybl.loadflow.Parameters` attribute can be set in the file. Enum-valued parameters are given by name,
as with `update_loadflow_params`: `component_mode` takes `MAIN_SYNCHRONOUS`, `MAIN_CONNECTED` or `ALL_CONNECTED`; the
deprecated `connected_component_mode` (`MAIN` or `ALL`) is converted to `component_mode`, which wins if both are set.

| Parameter           | Default                            | Description                                                                                                                                                                                                                                                                     |
|---------------------|------------------------------------|---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `provider`          | `OpenLoadFlow`                     | Load flow provider of new sessions. Changed per session with `set_loadflow_provider`; `get_loadflow_provider_info` lists the installed providers (e.g. `OpenLoadFlow`, `DynaFlow`).                                                                                             |
| `voltage_init_mode` | `UNIFORM_VALUES`                   | Initial voltage values for the iterative solver. Options: `UNIFORM_VALUES`, `PREVIOUS_VALUES`, `DC_VALUES`.                                                                                                                                                                     |
| `balance_type`      | `PROPORTIONAL_TO_GENERATION_P_MAX` | Method for distributing the slack power. Options: `PROPORTIONAL_TO_GENERATION_P_MAX`, `PROPORTIONAL_TO_GENERATION_P`, `PROPORTIONAL_TO_GENERATION_PARTICIPATION_FACTOR`, `PROPORTIONAL_TO_GENERATION_REMAINING_MARGIN`, `PROPORTIONAL_TO_LOAD`, `PROPORTIONAL_TO_CONFORM_LOAD`. |
| `distributed_slack` | `true`                             | Whether to distribute the slack power over several elements, as set by `balance_type`, instead of leaving it all on the slack bus.                                                                                                                                              |

##### Provider check

Not every provider supports every parameter. The session's provider checks the parameters with pypowsybl's
`check_loadflow_parameters` at three points:

| Tool                     | Checked                                                       | If the provider rejects them               |
|--------------------------|---------------------------------------------------------------|--------------------------------------------|
| `update_loadflow_params` | The new parameters, for an AC run.                            | The session keeps its previous parameters. |
| `set_loadflow_provider`  | The session's parameters, by the new provider, for an AC run. | The session keeps its previous provider.   |
| `run_loadflow`           | The session's parameters, for the requested AC or DC run.     | The load flow is not run.                  |

A rejection returns `"success": false` with the provider's explanation in `provider_messages`; for example, DynaFlow
rejects every DC load flow. A provider may also accept parameters but ignore one or replace a value (DynaFlow
ignores `write_slack_bus` and runs `MAIN_CONNECTED` as `MAIN_SYNCHRONOUS`, among others): the tool then succeeds and
lists these warnings in `provider_warnings`.

---

#### Visualization parameters (`pypowsybl_mcp/config/visualization_default_parameters.toml`)

Default rendering options for diagrams. These are loaded at server startup and apply to all visualization tools.

##### `[network_area_diagram]`

| Parameter                    | Default | Description                                                                                  |
|------------------------------|---------|----------------------------------------------------------------------------------------------|
| `low_nominal_voltage_bound`  | `-1`    | Lower voltage bound (kV) for filtering elements in area diagrams. `-1` means no lower bound. |
| `high_nominal_voltage_bound` | `-1`    | Upper voltage bound (kV) for filtering elements in area diagrams. `-1` means no upper bound. |

##### `[sld]` (Single Line Diagram)

| Parameter              | Default | Description                                                                                |
|------------------------|---------|--------------------------------------------------------------------------------------------|
| `topological_coloring` | `true`  | Color diagram elements according to their topological state (energized, de-energized, …). |
| `active_power_unit`    | `MW`    | Unit used to display active power values on the diagram.                                   |
| `reactive_power_unit`  | `MVAR`  | Unit used to display reactive power values on the diagram.                                 |

---

#### Session / cache limits (hardcoded in `server.py` and `proxy.py`)

These values are not configurable via environment variables; change them in source if needed.

| Constant                | Value             | Description                                              |
|-------------------------|-------------------|----------------------------------------------------------|
| `MAX_NUMBER_OF_CLIENTS` | `100`             | Maximum number of concurrent sessions kept in memory.    |
| `CLIENT_SESSION_TTL`    | `86400 s` (1 day) | Time-to-live for an idle session proxy.                  |
| `MAX_NUMBER_OF_GRIDS`   | `10`              | Maximum number of networks per session.                  |
| `GRID_TTL`              | `86400 s` (1 day) | Time-to-live for an idle network inside a session proxy. |
