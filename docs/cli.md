---
sidebar_position: 7
title: CLI Commands
---

# CLI Commands

The executable is `testbench-defect-service`. All commands support `--help` for detailed usage.

```bash
testbench-defect-service [COMMAND] [OPTIONS]
```

---

## Commands overview

| Command | Description |
|---|---|
| [`init`](#init) | Interactive wizard to create a new configuration file from scratch. |
| [`configure`](#configure) | Create or update an existing configuration interactively. |
| [`set-credentials`](#set-credentials) | Set the service username and password. |
| [`set-client-credential`](#set-client-credential) | Set or replace a client credential (e.g. the Jira password) in `.env`. |
| [`migrate`](#migrate) | Convert a legacy `.conf` / `.properties` configuration into a TOML configuration. |
| [`migrate workbook`](#migrate-workbook) | Convert legacy `.xls` defect workbooks into `.xlsx`. |
| [`start`](#start) | Start the defect service. |

---

## `init`

Create a new configuration file with an interactive wizard.

The wizard guides you through:
1. Service settings (host, port)
2. Credential setup (username, password)
3. Client selection (JSONL or Jira)
4. Client-specific configuration

```bash
testbench-defect-service init [--path PATH]
```

### Options

| Option | Description | Default |
|--------|-------------|---------|
| `--path PATH` | Path to the configuration file to create | `config.toml` |

### Examples

```bash
# Create config.toml in the current directory
testbench-defect-service init

# Create config at a custom path
testbench-defect-service init --path /etc/defect-service/config.toml
```

---

## `configure`

Update an existing configuration file interactively.

```bash
testbench-defect-service configure [OPTIONS]
```

### Options

| Option | Description |
|--------|-------------|
| `--path PATH` | Path to the configuration file to update (default: `config.toml`) |
| `--full` | Run the full configuration wizard (skip the menu) |
| `--service-only` | Configure service settings only (host, port, debug) |
| `--credentials-only` | Configure credentials only (username, password) |
| `--client-only` | Configure client settings only |
| `--view` | View the current configuration |

### Examples

```bash
# Interactive menu (default)
testbench-defect-service configure

# Update only service settings
testbench-defect-service configure --service-only

# View current configuration
testbench-defect-service configure --view
```

---

## `set-credentials`

Set or update the HTTP Basic Auth credentials used to protect API endpoints.
This command generates a secure password hash and salt and stores them in your configuration file.

```bash
testbench-defect-service set-credentials [OPTIONS]
```

### Options

| Option | Description |
|--------|-------------|
| `--config PATH` | Path to the configuration file (default: `config.toml`) |
| `--username TEXT` | Username (prompts interactively if not provided) |
| `--password TEXT` | Password (prompts interactively if not provided) |

### Examples

```bash
# Interactive (prompts for credentials)
testbench-defect-service set-credentials

# Non-interactive
testbench-defect-service set-credentials --username admin --password "s3cret!"
```

:::warning[Security]
Avoid passing passwords as command-line arguments in shared or audited environments, as they may appear in shell history. Prefer the interactive prompt or use an environment variable pipeline.
:::

---

## `set-client-credential`

Set or replace one credential of the configured client (for example the Jira password) in `./.env`. This is the way to rotate a credential, in particular one that is stored encrypted and cannot be edited by hand. The new value is always asked for with a masked prompt and a confirmation; it is never passed on the command line.

```bash
testbench-defect-service set-client-credential [OPTIONS] [VARIABLE]
```

`VARIABLE` is the credential's environment variable, e.g. `JIRA_PASSWORD`. If it is omitted, the command lists the credentials of the configured client to choose from.

### Options

| Option | Description |
|--------|-------------|
| `--path PATH` | Path to the app configuration file (default: `config.toml`) |
| `--storage [plain\|dpapi-user\|dpapi-machine]` | How to store the value: plain text, or encrypted with Windows DPAPI for the current user or for this machine. Default: asks on Windows, plain text elsewhere. |

### Examples

```bash
# Choose the credential and the storage interactively
testbench-defect-service set-client-credential

# Replace the Jira password, encrypted for the current Windows user
testbench-defect-service set-client-credential JIRA_PASSWORD --storage dpapi-user
```

The other variants of the variable (`<VARIABLE>`, `<VARIABLE>_FILE`, `<VARIABLE>_DPAPI`) are removed from `.env`, because the service refuses to start when more than one is set. Restart the service to use the new value. See [Encrypted credentials on Windows](clients/jira-client.md#encrypted-credentials-on-windows-_dpapi).

---

## `migrate`

Convert a legacy `.conf` / `.properties` configuration into a TOML configuration file.

The previous TestBench defect wrappers were configured with a Jira `.conf` file or an Excel
`.properties` file. `migrate` reads one of those, asks for the settings the legacy format
never carried - how to authenticate against Jira, and the credentials that protect the
service's own API - and writes a ready-to-use configuration file.

The converted values are validated against the same client models the service uses at
startup, so anything the service would reject is reported during the migration instead of
on the first start. A legacy file the converter cannot read is rejected with the file and
line number — and, when the line is separated the other format's way, with the `--type` to
use instead. Legacy entries that have no equivalent in the new configuration are listed
before the file is written, so a partial migration cannot pass for a complete one.

```bash
testbench-defect-service migrate --from PATH [OPTIONS]
```

:::tip
The [Migration guide](migration.md) walks through the whole procedure — which legacy keys are
carried over, what you are asked for, and how to reconnect TestBench afterwards.
:::

### Options

| Option | Description | Default |
|--------|-------------|---------|
| `--from PATH` | Legacy `.conf` or `.properties` file to convert (required) | - |
| `--path PATH` | Path to the configuration file to write | `config.toml` |
| `--type [excel\|jira]` | Legacy source type | detected from the file extension |
| `--readonly true\|false` | Whether TestBench may not write to the defect source. Overrides the legacy file | Excel: from the legacy file, else asked. Jira: from the legacy file, else `true` |
| `--xls-mode [readonly\|convert]` | What becomes of `.xls` workbooks, see below | asked |

The source type follows from the extension: `.conf` is a Jira wrapper configuration,
`.properties` an Excel one. Pass `--type` when the file has been renamed and the extension
no longer says which format it is.

#### Writing back, and `.xls` workbooks

The legacy Excel connector always wrote to its files. Whether the converted Excel client
does is therefore not defaulted: it comes from `--readonly`, else from the legacy file's
`readOnly`, and is asked for when neither says.

`.xls` workbooks can only be read by this service. With `fileType=.xls` you choose one of two
ways, with `--xls-mode` or when asked:

- **`readonly`** — the `.xls` files stay, Excel is the leading side, and TestBench does not
  write back. The configuration gets `readonly = true`. A legacy file with `readOnly=true`
  makes this choice by itself.
- **`convert`** — the workbooks below `excelFilePath` are converted to `.xlsx` as with
  [`migrate workbook`](#migrate-workbook), and the configuration gets `file_type = ".xlsx"`
  and, unless `--readonly true` is given, `readonly = false`. This needs Windows with
  Microsoft Excel, loses macros, and renames each `.xls` to `.xls.bak`, so scripts and sync
  hooks that open the `.xls` files must be changed. `<Project>.properties` files beside the
  workbooks are switched to `.xlsx` too. If any workbook fails, nothing is written and no
  workbook is renamed.

Without a terminal to ask on — in a script, say — `migrate` stops and names the option to
pass instead of guessing.

### Examples

```bash
# Convert a legacy Jira wrapper configuration
testbench-defect-service migrate --from jira.conf

# Convert a legacy Excel wrapper configuration to a custom path
testbench-defect-service migrate --from genericexcel.properties --path /etc/defect-service/config.toml

# Convert a wrapper file whose extension no longer identifies the format
testbench-defect-service migrate --from wrapper.txt --type jira

# Convert an Excel configuration with .xls workbooks, converting them to .xlsx
testbench-defect-service migrate --from genericexcel.properties --xls-mode convert
```

:::info[Existing configurations]
If the target file already exists you are asked to confirm, and it is renamed to
`config.toml.backup` (timestamped when a backup is already present) before the new file is
written. The conversion runs to completion first, so cancelling any prompt leaves your
existing configuration exactly as it was.
:::

:::note
Only the Jira and Excel clients have a legacy wrapper format to migrate from. Configure the
JSONL client with [`init`](#init) or [`configure`](#configure).
:::

---

## `migrate workbook`

Convert legacy `.xls` defect workbooks into the `.xlsx` format the Excel client can write to.

The Excel client reads both formats but can only *write* `.xlsx`: a `.xls` project must be
configured with `readonly = true`, or the service does not start. This command converts the
workbooks once, so the project can sync both ways.

```bash
testbench-defect-service migrate workbook PATH [--config FILE ...]
```

`PATH` is either a single `.xls` file or a folder, which is searched **recursively**. Each
workbook is written as an `.xlsx` file beside the original.

The client picks its defect file by `file_type`, so it keeps reading the `.xls` until the
configuration says `.xlsx`. With `--config`, the command does that as well:

- every `file_type` / `fileType` of `.xls` in the named files is set to `.xlsx` — only that
  line changes, comments and layout stay;
- the same happens in `<Project>.properties` files beside the converted workbooks;
- each converted `.xls` is renamed to `.xls.bak`, so only one workbook remains per project.

If any workbook fails to convert, no configuration is changed and no workbook is renamed.
Without `--config`, the `.xls` files and the configuration are left as they are.

Either way, the command ends with a list of what is still to do by hand — for instance
setting `readonly = false` when the configuration still says `true`, or changing scripts and
sync hooks that open the `.xls` files.

### Options

| Argument / option | Description | Default |
|--------|-------------|---------|
| `PATH` | A `.xls` file, or a folder to search recursively (required) | - |
| `--config FILE` | Configuration file of the Excel client (TOML or `.properties`) to switch to `.xlsx`. Can be given more than once | - |

### Examples

```bash
# Convert a single workbook
testbench-defect-service migrate workbook "current baseline.xls"

# Convert every .xls below a folder
testbench-defect-service migrate workbook C:\defects\baselines

# Convert the project folders and switch the service configuration to .xlsx
testbench-defect-service migrate workbook C:\defects --config config.toml
```

Each workbook is reported on its own line, followed by a tally:

```text
Found 3 .xls workbook(s). Starting Microsoft Excel...

  converted: current baseline.xls -> current baseline.xlsx
  skipped:   archive\old baseline.xls (target already exists)
  failed:    archive\corrupt.xls: Excel could not open the file

1 converted, 1 skipped, 1 failed

Still to do:
  1. ...
```

A workbook that already has an `.xlsx` beside it is **skipped**, never overwritten — so
re-running the command over a folder is safe. A workbook Excel cannot open is reported and
the rest of the batch still converts; the command then exits with a non-zero status.

:::warning[Requires Windows and Microsoft Excel]
The conversion drives an installed Microsoft Excel through COM automation, which keeps
formatting, column widths and formulas intact — a conversion through a Python library would
reduce the workbook to bare cell values. It therefore only runs on Windows with Excel
installed, and needs the optional `convert` extra:

```bash
pip install testbench-defect-service[convert]
```

Excel runs hidden in a separate instance, so it will not disturb workbooks you already have
open. Macros are not carried over, because `.xlsx` cannot hold them.
:::

---

## `start`

Start the defect service.

```bash
testbench-defect-service start [OPTIONS]
```

### Options

| Option | Description | Default |
|--------|-------------|---------|
| `--config PATH` | Path to the configuration file | `config.toml` |
| `--client-class TEXT` | Client class name or module path (overrides config) | from config |
| `--client-config PATH` | Path to client configuration file (overrides config) | from config |
| `--host HOST` | Host to bind to | `127.0.0.1` |
| `--port PORT` | Port to listen on | `8030` |
| `--dev` | Run in development mode (debug + auto reload) | off |
| `--ssl-cert PATH` | Path to SSL certificate file for HTTPS | — |
| `--ssl-key PATH` | Path to SSL private key file for HTTPS | — |
| `--ssl-ca-cert PATH` | Path to CA certificate file for client verification (mTLS) | — |

Command-line arguments take **precedence** over configuration file settings.

After the banner, the log names what the service is about to serve:

```text
Starting TestBenchDefectService v0.4.0
  Reader:   Excel
  Source:   C:/defects [read-only (.xls)]
  Config:   config.toml [client_config]
  Python:   3.12.4 (CPython)
  Platform: Windows 11 AMD64
```

`Source` is shown for the built-in readers only. An Excel source is marked `[read-only]`, or
`[read-only (.xls)]` for legacy workbooks. `Config` names the separate client configuration
file, or `config.toml [client_config]` when the client is configured in the main file.

:::info[Built-in client class names]
When using `--client-class`, you can specify:
- `JsonlDefectClient` — for JSONL file storage
- `JiraDefectClient` — for Jira Cloud / Data Center

Or provide a custom client (e.g. `custom_client.py` or `custom_client.CustomClass`).
:::

### Examples

```bash
# Start with defaults
testbench-defect-service start

# Development mode
testbench-defect-service start --dev

# Override host and port
testbench-defect-service start --host 0.0.0.0 --port 9000

# Use a different client
testbench-defect-service start --client-class JiraDefectClient --client-config jira.toml

# Use a custom client class
testbench-defect-service start --client-class custom_client.CustomDefectClient

# Start with HTTPS
testbench-defect-service start --ssl-cert certs/server.crt --ssl-key certs/server.key

# Start with mutual TLS (mTLS)
testbench-defect-service start --ssl-cert certs/server.crt --ssl-key certs/server.key --ssl-ca-cert certs/ca.crt
```

---

## Getting help

```bash
# General help
testbench-defect-service --help

# Help for a specific command
testbench-defect-service start --help
testbench-defect-service configure --help
```
