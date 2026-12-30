# PyPowsybl MCP Server

> **Prototype status.** This project is under active development and is not yet production-ready. APIs, tool
> signatures, and configuration options may change between releases without notice. Feedback and contributions are
> welcome, but use in critical production systems is discouraged until a stable release is declared.

`pypowsybl-mcp` exposes `pypowsybl` power-system capabilities through an MCP server, so LLM clients such as Codex,
Claude Desktop, Cursor, or custom agents can inspect networks, run studies, generate diagrams, and export results
through standard MCP tool calls.

The server is stateful: each MCP session keeps its own loaded networks, active variant, load-flow parameters, and
analysis context in memory. This makes multi-step investigations practical without reloading the same grid at every
turn.

## Features

- `30+` MCP tools grouped by domain: I/O, network management, visualization, load flow, security analysis,
  sensitivity analysis, session management, and code export.
- Load networks from local files or remote URLs, or create standard IEEE test networks directly from the MCP client.
  A load can take importer parameters and post-processors (e.g. `EntsoeCategory`, which tags the generating units of a
  CGMES file whose type maps to an ENTSO-E category) and a CGMES boundary set, either one the server provides or one
  downloaded from a URL; `get_import_options` lists what a format accepts, and the answer warns about any option the
  file's importer ignored.
- Read the IIDM extensions a network carries (`list_network_extensions`, `get_network_extension_data`), or join them
  onto an element table: `attach=["load_detail"]` gives each load its fixed and variable part, and
  `attach=["entsoe_category"]` the ENTSO-E category of the generators tagged by `EntsoeCategory`.
- Inspect and modify network elements, open/close switches, manage variants, and compare alternative operating states.
- Extend a grid from the MCP client with one generic, introspection-driven tool: substations, voltage levels,
  loads, generators, batteries, shunts, SVCs, lines, transformers, HVDC links, limits and tap changers — the
  attributes of each type are read from the installed `pypowsybl`, so a whole connection study (a new datacenter,
  say) is one call. Elements can be removed again, with their switching equipment, and lines cut at a new
  substation or tapped into one, and merged back. These tools come from the
  [grid-extension plugin](docs/grid_extension.md), shipped with the server and active by default; studies that
  never build equipment (real-time ones) turn it off with `MCP_DISABLED_PLUGINS=grid_extension`.
- Run AC/DC load flows, adjust session-specific load-flow parameters, and switch load-flow providers when available.
- Run contingency and sensitivity studies, including N-1 security analysis, PTDF, DCDF, PSDF, and custom sensitivity
  workflows.
- Generate single-line diagrams and network-area diagrams, with downloadable artifacts served by the MCP server.
- Export the current network and generate standalone Python scripts that reproduce the session workflow.
- Hand a large result over as a file rather than inlining it: the read tools that can return a big table
  (`check_voltage_violations`, `check_current_violations`, `get_network_element_data`, `compare_variants`,
  `run_security_analysis`) take `return_as="artifact_json"` or `"artifact_csv"` and answer with the counts, the
  columns, a preview and a download link. Nothing is truncated, and the rows are fetched over plain HTTP by whoever
  needs them instead of travelling through the client's context.
- Keep per-session state with TTL-based caches so a client can work iteratively on the same study.
- Report what the server is holding through a read-only admin HTTP API (`/admin/health`, `/admin/sessions`):
  active sessions, their contents, their activity, and process memory.

## Documentation

- [Getting Started](docs/getting_started.md): install, configure, launch, and run a first analysis.
- [Architecture Overview](docs/architecture.md): server structure, tool groups, and request lifecycle.
- [Tools Reference](docs/tools_reference.md): catalogue of all MCP tools.
- [Configuration Reference](docs/configuration.md): environment variables and TOML defaults.
- [MCP Client Integration](docs/mcp_client_integration.md): connect Codex, Claude Desktop, Cursor, or a custom agent.
- [Sessions & State](docs/mcp_sessions.md): session lifecycle, cache TTL, and session pinning.
- [Monitoring](docs/monitoring.md): the admin HTTP API for active sessions and server health.
- [Grid extension plugin](docs/grid_extension.md): the element creation and removal tools, and
  [how they work](docs/element_creation_and_removal.md).
- [Plugins](docs/plugins.md): extend the server with your own tools, resources, and prompts.
- [Upgrading pypowsybl](docs/upgrading_pypowsybl.md): what checks itself, what to review, and in which order.

## Prerequisites

- Python `3.11+`
- [`uv`](https://github.com/astral-sh/uv)
- A `pypowsybl` backend 
- Docker, if you want to run the server in a container
- An OpenAI-compatible API key only if you plan to use `generate_python_script`

## Installation

Create and activate a virtual environment:

```bash
uv venv --python 3.13
source .venv/bin/activate
```

Install the server from PyPI (the open-source `pypowsybl` backend is included by default):

```bash
uv pip install pypowsybl-mcp
```

Or, from a clone of the repository, install it from source:

```bash
uv pip install .
```

## Configuration

Write the configuration template to `.env`, then adjust the values for your environment:

```bash
pypowsybl-mcp --env-template > .env
```

This writes a commented template of every setting; it overwrites an existing `.env`.

Minimal local configuration:

```dotenv
MCP_PORT=9992
MCP_PUBLIC_ADDRESS=localhost
LOG_DIR=logs

# Required only for generate_python_script
OPENAI_API_KEY=sk-...
OPENAI_DEFAULT_MODEL=gpt-5.4
```

Useful variables:

- `MCP_PORT`: HTTP port used by the MCP server.
- `MCP_PUBLIC_ADDRESS`: host or IP embedded in generated download URLs, with `MCP_PORT`, or a full URL, used as it is.
  Use a value reachable from the MCP client.
- `MCP_AUTH_TOKEN`: protects admin-only session tools. Do not expose it to normal LLM clients unless you explicitly
  want them to access those tools.
- `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_DEFAULT_MODEL`: only needed for the `generate_python_script` tool.

See [Configuration Reference](docs/configuration.md) for the full list.

## Running the Server

### Local

Start the server from the folder that holds your `.env` (it is also found in a parent folder). With the package
installed in the active environment:

```bash
pypowsybl-mcp
```

Without installing it first, `uvx` runs it straight from PyPI:

```bash
uvx pypowsybl-mcp
```

From a clone of the repository:

```bash
uv run pypowsybl-mcp
```

`python -m pypowsybl_mcp.server` also works. `pypowsybl-mcp --version` prints the installed version, which the
server also logs when it starts.

The MCP endpoint is exposed over streamable HTTP at:

```text
http://localhost:9992/mcp
```

Generated files are served through temporary download URLs under:

```text
http://localhost:9992/download/<token>/<filename>
```

### Docker

```bash
docker compose up --build
```

The container runs the `pypowsybl-mcp` command. Useful notes:

- The server listens on `MCP_PORT` (default `9992`): set it in `.env`. The compose file uses the host's network, so
  the port is opened directly on the host. Without compose, pass the port and publish it, e.g.
  `docker run -e MCP_PORT=8080 -p 8080:8080 pypowsybl-mcp:latest`.
- Put network files in `./data`; they are mounted in the container as `/app/data`.
- Logs are written to `./logs/pypowsybl_mcp.log`, and the HTTP request lines to `./logs/access.log` (mounted as `/app/logs`, rotated every 10 MB, the 10 most recent rotated files kept, gzipped). `docker compose logs` shows both. Set `LOG_LEVEL` (default `INFO`) to change how much is logged, and `LOG_FORMAT=json` for a file that log collection tools can read; see [Configuration](docs/configuration.md).
- Set `HOST_UID` and `HOST_GID` in `.env` if you need mounted files to keep the right ownership.
- The Java heap of pypowsybl is limited to 16 GB: set `GRAALVM_OPTIONS` (e.g. `-Xmx8g`) in `.env` to change it. Outside
  Docker, set it in the shell; see [Configuration](docs/configuration.md#java-memory-graalvm_options).

## Configure Codex

The PyPowsybl server must already be running before Codex can connect to it. The server listens on `MCP_PORT` when set, or `9992` by default.

Add the MCP server to Codex in either:

- `~/.codex/config.toml` for a user-level setup
- `.codex/config.toml` for a project-scoped setup

Example configuration:

```toml
[mcp_servers.pypowsybl]
url = "http://localhost:9992/mcp"
```

For a remote deployment, replace `localhost` with the real host or domain, use the port configured by `MCP_PORT`, and
make sure `MCP_PUBLIC_ADDRESS` is set to that same reachable address, otherwise download links returned by export and
visualization tools will not work from Codex.

After saving the configuration:

1. Restart Codex, or reload MCP settings if you are using a UI flow.
2. Open the project in Codex.
3. Ask Codex to use the `pypowsybl` tools, for example:

```text
Create an IEEE 14-bus network, run an AC load flow, and summarize the voltage profile.
```

Important:

- This server uses the `streamable-http` MCP transport, not `stdio`.
- Do not give Codex the `MCP_AUTH_TOKEN` in its MCP configuration unless you intentionally want Codex to access the
  admin-only session tools.

## Configure Claude

The PyPowsybl server must already be running before Claude can connect to it. The server listens on `MCP_PORT` when set, or `9992` by default.

Add the MCP server to Claude Desktop's configuration file, usually located at:

- `~/Library/Application Support/Claude/claude_desktop_config.json` on macOS
- `%APPDATA%\Claude\claude_desktop_config.json` on Windows

Example configuration:

```json
{
  "mcpServers": {
    "pypowsybl": {
      "type": "streamable-http",
      "url": "http://localhost:9992/mcp"
    }
  }
}
```

For a remote deployment, replace `localhost` with the real host or domain, use the port configured by `MCP_PORT`, and
make sure `MCP_PUBLIC_ADDRESS` is set to that same reachable address, otherwise download links returned by export and
visualization tools will not work from Claude.

After saving the configuration:

1. Restart Claude Desktop so it reloads the MCP settings.
2. Confirm the `pypowsybl` tools appear in Claude's tool list.
3. Ask Claude to use the `pypowsybl` tools, for example:

```text
Create an IEEE 14-bus network, run an AC load flow, and summarize the voltage profile.
```

Important:

- This server uses the `streamable-http` MCP transport, not `stdio`. Claude Desktop versions that only support `stdio`
  cannot connect directly.
- Do not give Claude the `MCP_AUTH_TOKEN` in its MCP configuration unless you intentionally want Claude to access the
  admin-only session tools.

## Other MCP Clients

The same running server can be connected to other MCP clients that support streamable HTTP, such as:

- Cursor
- Custom Python agents using `openai-agents`

See [MCP Client Integration](docs/mcp_client_integration.md) for examples.

Because the server keeps state across tool calls, it only serves stateful MCP sessions opened with the `initialize`
handshake. Clients that support it fall back to the handshake automatically; requests made in a stateless protocol
version (`2026-07-28` and later) are refused. See [Sessions & State](docs/mcp_sessions.md).

## Example Prompts

- `Load the network from /app/data/my_grid.xiidm and list all generators.`
- `Create an IEEE 118 network, run a DC load flow, and report overloaded lines.`
- `Run an N-1 security analysis on the current network using automatically generated contingencies.`
- `Show me a single-line diagram for substation S1.`
- `Export the current network and give me the download link.`
- `Generate a Python script that reproduces the current study.`

## Skills and Server Instructions

Tool descriptions stay short: what a tool does, when to use it, and its arguments. The procedures that drive several
tools for one task live in skills, in the [Agent Skills](https://agentskills.io/specification) layout that Claude and
pydantic-ai read: one directory per skill, `pypowsybl_mcp/skills/<name>/SKILL.md`, with `name` (the directory name)
and `description` frontmatter:

| Skill                         | What it covers                                                                                       |
|-------------------------------|------------------------------------------------------------------------------------------------------|
| `pypowsybl-loadflow`          | Provider and parameter check, AC/DC run, non-convergence, server-side reading of overloads and voltages |
| `pypowsybl-security-analysis` | Contingency set, filters, reading `post_contingency` and `ranked_violations`, drill-down in a variant |
| `pypowsybl-sensitivity`       | Choosing between DC/AC sensitivity, PTDF, PSDF, DCDF and the custom analysis, ids, zones, matrices   |
| `pypowsybl-variants`          | What-if studies in a cloned variant, what a variant does not isolate, `compare_variants`              |
| `pypowsybl-element-types`     | Naming element types (`element_type` arguments)                                                      |
| `pypowsybl-remote-resource`   | Fetching the pypowsybl API documentation                                                             |
| `pypowsybl-grid-extension`    | Creating and removing equipment, topology changes (from the `grid_extension` plugin)                 |

Each skill is exposed in two ways:

- **MCP Skills extension** ([SEP-2640](https://github.com/modelcontextprotocol/modelcontextprotocol/pull/2640), in
  beta in the MCP SDK):
  - `skills/list` and `skills/get` return each skill's frontmatter and its files, with their size and SHA-256 digest, so
    a client can tell whether its cached copy is current without downloading the skill;
  - `skill://<name>/SKILL.md`, and `skill://<name>/<path>` for each other file of the skill (e.g.
    `references/removal.md`), are resources. They are also listed by `resources/list`, so any client supporting
    `resources/read` can read them.

  The files are read once at startup and served from memory, so what a client reads always matches the digests.
  The earlier URIs `skills://skills/element-types`, `skills://skills/remote-resource` and
  `skills://skills/grid-extension` are kept for one release.
- **MCP prompt** named after the skill. Clients like Claude Code surface it as a slash command (e.g.
  `/mcp__<server-name>__pypowsybl-remote-resource`) to inject the instructions into the conversation.
  The prompt holds `SKILL.md` only: it names the skill's other files, to read as resources when needed.

For agents with native skill support, copy a skill directory as it is: to `.claude/skills/` in your project (or
`~/.claude/skills/` for all projects) for Claude Code, or to a directory a pydantic-ai `Skills` capability reads
(`.agents/skills/` by default). The agent then triggers it on its own.

The few rules that hold for every tool (the current network and working variant, load-flow invalidation after an
edit, `InitialState` as the default variant of reads, server-side filtering, where the skills are) are sent as the
server's MCP `instructions` at initialization (`SERVER_INSTRUCTIONS` in `pypowsybl_mcp/server.py`).

### API Documentation Skill

The server can fetch official pypowsybl API documentation on demand with two tools that both return the
markdown directly in a `content` field (so any agent can use them, even one that cannot issue
`resources/read`):

- `read_resource(resource_id)` — return a page **already cached** for the session, instantly; reports a
  cache miss otherwise.
- `get_online_resource(class_object, method_name)` — **download** a page and cache it. Call it with a module
  name (e.g. `network`) and an empty `method_name` to list the module's methods, then with a specific
  `method_name` to get its detailed documentation.

The recommended workflow is: fetch a page with `get_online_resource`, and use `read_resource` only to read
again a page already fetched in the session. Pages are cached per session under the ids `{class_object}` (module page) and
`{class_object}-{method_name}` (method page), also reachable as `resources://temp/{id}` for clients that do
support `resources/read`.

The workflow instructions live in the `pypowsybl-remote-resource` skill
([`pypowsybl_mcp/skills/pypowsybl-remote-resource/SKILL.md`](pypowsybl_mcp/skills/pypowsybl-remote-resource/SKILL.md)); the `get_online_resource`
description keeps the rule that matters on every call: answer pypowsybl API questions from the fetched documentation,
not from memory.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to set up the environment, run tests, and submit pull requests.

## Development

Install the package with development tools (open-source backend is included by default):

```bash
uv pip install -e ".[dev]"
```

Then run the test suite and linter:

```bash
uv run pytest
uv run ruff check .
uv run ruff format .
```

Tests live in `tests/` and the main source code lives in `pypowsybl_mcp/`.

## License

See [LICENSE.md](LICENSE.md).
