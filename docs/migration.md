---
sidebar_position: 4
title: Migration
---
# Migration

This page covers three migrations:

- [From the legacy Defect Service to the new service](#from-the-legacy-defect-service-to-the-new-service): switch TestBench from the previous Defect Service setup to `testbench-defect-service` without losing synchronization.
- [Converting a legacy wrapper configuration](#converting-a-legacy-wrapper-configuration): turn an existing Jira `.conf` or Excel `.properties` file into a `config.toml` with the `migrate` command.
- [Moving Jira credentials out of config.toml](#moving-jira-credentials-out-of-configtoml): upgrade an existing installation whose Jira credentials are still stored in `config.toml`.

---

## From the legacy Defect Service to the new service

Use this procedure to migrate from the legacy Defect Service setup to the new architecture without losing synchronization.

:::warning
During setup and integration, the new service name must be exactly the same as the old service name. Any mismatch will break the integration.
:::

### Migration steps

1. **Set up the new Defect Service**
   Initialize and configure `testbench-defect-service` in your environment.

   :::tip[Convert the old configuration instead of retyping it]
   If the previous setup used a Jira `.conf` or an Excel `.properties` wrapper file, convert it
   directly:

   ```bash
   testbench-defect-service migrate --from jira.conf
   ```

   [Converting a legacy wrapper configuration](#converting-a-legacy-wrapper-configuration)
   covers what is carried over and what you are asked for.
   :::

   :::tip
   If you are migrating an existing setup, use the values from your current DMProxy `.properties` files as input for the service configuration. This is especially helpful when running the configuration wizard, because you can reuse the existing service-related values instead of entering them again manually. For the initial setup flow, see [Quickstart](getting-started/quickstart.md) and [Configuration](configuration.md).

   The current DMProxy configuration is usually the best reference for the values you need during migration:

   - Use the existing repository name from the [wrapper configuration](testbench-integration.md#1-wrapper-configuration).
   - Use the current connection details from the [service settings](testbench-integration.md#2-service-settings).
   :::

   Requirement: The configured service name must match the previous service name character-for-character.
2. **Integrate with DMProxy**
   Register the new service in DMProxy as described in [TestBench Integration](testbench-integration.md#configuration-in-testbench).

   Requirement: The service name used in DMProxy must be identical to the previous service name.
3. **Start both services**
   After configuration is complete, start:

   - `testbench-defect-service`
   - `DMProxy`
4. **Update credentials in TestBench**
   Open TestBench and go to Defect Manager. Update the credentials for the migrated service connection.
5. **Reselect and synchronize the project**
   Complete the migration in your project workspace:

   - Reselect the project once in the UI (even if it is already selected).
   - Trigger a manual synchronization.

---

## Converting a legacy wrapper configuration

Earlier TestBench defect wrappers were configured with a Jira `.conf` file or an Excel
`.properties` file. The `migrate` command reads one of those files and writes an equivalent
`config.toml` for this service, so you do not have to re-enter settings that the old file
already holds.

```bash
testbench-defect-service migrate --from PATH [--path PATH] [--type excel|jira]
```

:::note
Only the Jira and Excel clients have a legacy wrapper format. There is nothing to migrate for
the JSONL client — configure it with [`init`](cli.md#init).
:::


### Before you start

1. **Locate the legacy file.** It is the file the old wrapper was started with — a `.conf` for
   Jira, a `.properties` for Excel. In a DMProxy installation it usually sits next to the
   wrapper, e.g. `C:\imbus\TestBench\iTB_DMProxy\jiraRest\` or `C:\imbus\TestBench\iTB_DMProxy\excel\`.
2. **Install the matching extra.** The migration validates against the client model, and the
   Jira flow refuses to run without the Jira dependencies:

   ```bash
   pip install "testbench-defect-service[jira]"    # or [excel]
   ```

   See [Installation](getting-started/installation.md).
3. **Keep the old file.** `migrate` only reads it; it is never modified. Leave it in place until
   the new service has synchronized successfully.
4. **Note the service name.** The `name` / `systemName` from the legacy file must stay
   character-for-character identical, or TestBench will not recognize the migrated connection.
   See [From the legacy Defect Service to the new service](#from-the-legacy-defect-service-to-the-new-service).


### What the command does

1. Detects the legacy format from the file extension (`.conf` → Jira, `.properties` → Excel).
2. Parses the file with the parser for that format. A line it cannot read, or a key set twice
   to two different values, aborts the migration and names the file and line number.
3. Asks for the settings the legacy format never carried — the service credentials, and for
   Jira the authentication method.
4. Validates the result against the same client model the service loads at startup, filling in
   documented defaults for everything the legacy file does not mention.
5. Lists the legacy entries that have no equivalent in the new configuration, so a setting
   that mattered can be applied by hand.
6. Writes the TOML file.

The conversion runs to completion **before anything is written**. Cancelling a prompt, or a
value the service would reject, aborts the migration and leaves an existing configuration
exactly as it was.


### Migrating a Jira wrapper (`.conf`)

```bash
testbench-defect-service migrate --from jira.conf
```

A legacy `.conf` file is a list of `key: value` lines; `#` starts a comment and surrounding
double quotes are stripped:

```conf
# jira.conf
wrapper.name: "JiraService"
wrapper.readonly: false
wrapper.timeout_seconds: 30
jira.baseUri: "https://your-domain.atlassian.net"
jira.baseQuery: "project = BUG ORDER BY created DESC"
jira.username: "jira-user@example.com"
```

#### What is carried over

| Legacy key                  | TOML option    | Notes                                             |
| --------------------------- | -------------- | ------------------------------------------------- |
| `wrapper.name`            | `name`       | The display name TestBench uses. Must not change. |
| `jira.baseUri`            | `server_url` | Also pre-fills the server URL prompt.             |
| `jira.baseQuery`          | `defect_jql` | The JQL that selects the defects to read.         |
| `wrapper.readonly`        | `readonly`   | See the warning below.                            |
| `wrapper.timeout_seconds` | `timeout`    |                                                   |
| `jira.projectQueries`     | `itb_projects` | One entry per TestBench project, see below.     |

##### Per-project queries (`jira.projectQueries`)

A `jira.projectQueries` block gives individual TestBench projects their own JQL. Blocks are
written as `key: {` … `}`; commas after entries and quoted keys are accepted:

```conf
jira.projectQueries: {
   "Filter-ITB": {
     project: "ITB"
     query: "project='{project}' AND issuetype in (Bug, Improvement) AND customer is not EMPTY"
   }
   "All-Issues-of-TST": {
     project: "TsT"
     query: "project='{project}'"
   }
}
```

Each entry becomes an [`itb_projects`](clients/jira-client.md#per-testbench-project-jql) entry
named after its `project`, with its `query` as `defect_jql`. The entry name (`Filter-ITB`) is
not carried over:

```toml
[testbench-defect-service.client_config.itb_projects."ITB"]
defect_jql = "project='{project}' AND issuetype in (Bug, Improvement) AND customer is not EMPTY"

[testbench-defect-service.client_config.itb_projects."TsT"]
defect_jql = "project='{project}'"
```

The migration stops before any prompt if an entry has no `project` or `query`, or if two
entries give the same project different queries. Other keys inside an entry are reported as not
carried over.

`jira.username` (also `jira.user` / `jira.login`) is used as the **default for the username
prompt**, not written directly — which credentials are needed depends on the authentication
method you choose.

Every other key in the `.conf` is ignored. The old wrapper's field mapping has no equivalent in
the new Jira client, which is configured through `field_mappings`, `status_mapping` and the
per-project options described on the [Jira client](clients/jira-client.md) page. Options the
`.conf` says nothing about are written with the client model's documented defaults, so the
generated file is complete and self-explanatory.

#### What you are asked for

| Prompt                                                                       | Why                                                                                                                                                            |
| ---------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Service credentials** (username, password)                           | They protect this service's own HTTP API and have no counterpart in the legacy wrapper. A fresh`password_hash` and `salt` are derived from what you enter. |
| **Jira authentication** (`auth_type` and the credentials it implies) | The legacy wrapper stored its Jira credentials outside the`.conf`.                                                                                           |

The authentication prompts are the same ones [`configure`](cli.md#configure) uses, including the
choice of `basic`, `token`, `oauth1`, `oauth2 2LO (service account)` and
`oauth2 3LO (user account)`.

For the OAuth2 flows:

- The **client secret** is written to `.env` as `JIRA_OAUTH2_CLIENT_SECRET`, never into the
  TOML file.
- For **3LO**, the browser-based OAuth wizard runs when no refresh token is available, and the
  resulting refresh token is stored in the token cache rather than in the configuration.

:::warning[Writing back is a decision]
**Jira:** a `.conf` that says nothing about writing is converted into a **read-only** client.
The old wrapper was set up per system by an administrator, so silently granting write access
would be the more dangerous guess. Pass `--readonly false`, or set `wrapper.readonly: false`
in the `.conf` before migrating, if the service must create and update defects.

**Excel:** the old connector always wrote, so nothing is defaulted. `readonly` comes from
`--readonly`, else from the legacy `readOnly`, and is asked for when neither says. `.xls`
workbooks can only be read: you either keep them read-only or let `migrate` convert them to
`.xlsx` (`--xls-mode readonly|convert`, see [`migrate`](cli.md#writing-back-and-xls-workbooks)).
Without a terminal, `migrate` stops and names the option to pass.
:::


### Migrating an Excel wrapper (`.properties`)

```bash
testbench-defect-service migrate --from genericexcel.properties
```

A legacy `.properties` file is read exactly as the legacy connector read it, with Java's
`Properties` rules — the service reads a `<Project>.properties` file the same way:

- `key=value`, `key: value` or `key value`; `#` and `!` start a comment.
- `\` is an escape character: write a Windows path as `C:\\scripts\\export.bat`. A single
  `\s` is just `s`, so `C:\scripts` would become `C:scripts`. `\uXXXX` is a Unicode
  character, and a `\` at the end of a line continues the value on the next one.
- The file is ISO-8859-1, as Java read it; a UTF-8 file is recognised as well.
- Every value is trimmed, except `defect.id.prefix`.
- Lists — `controlFields` and `<field>.value` — are split at `separator`, as the connector
  split them, and at `,` only when `separator` is not set.

```properties
# genericexcel.properties
systemName=Excel
excelFilePath=C:\\defects\\excel
fileType=.xlsx
worksheetName=Defects
readOnly=false
separator=,
defects.header.line=1
defects.data.startingLine=2
defect.id.columnNo=1
defect.title.columnNo=2

defect.lastedited.columnNo=5
# The prefix ends in a space, which is kept: ids look like "Bug 0117".
defect.id.prefix=Bug 

# Every field listed here needs its <field>.columnNo, or the migration stops.
controlFields=status,priority,class
status.columnNo=7
status.value=open,in_progress,closed
priority.columnNo=8
priority.value=high,low
class.columnNo=9
class.value=bug,feature

status.controlfield.name=status
open.transition.number=1
open.transition1=open-in_progress
in_progress.transition.number=1
in_progress.transition1=in_progress-closed

presync.manual.command="C:\\scripts\\export.bat" "%1"

udf.attr.number=1
udf.attr1.name=Customer
udf.attr1.column=10
udf.attr1.type=0
```

#### What is carried over

The Excel client reads the legacy key names itself, so the whole file is converted:

- **Scalar keys** — `systemName`, `excelFilePath`, `defect.id.columnNo` and the rest — map onto
  their modern option through the aliases listed under
  [Key mapping](clients/excel-client.md#key-mapping).
- **Composite keys** are reassembled into their nested shape: `controlFields` plus the
  per-field `*.columnNo` / `*.value` keys become `control_fields`, `*.transition<n>` entries
  become `transitions` on the control field they belong to, and `udf.attr<n>.*` become `udfs`.
- **Control field names are kept** as they are in the file. A field called `class` stays `class`,
  which is what the TestBench project that was synchronized through the old wrapper sends.
- **Status transitions** written the wrapper's way — `<state>.transition<n>=<state>-<next>` —
  land on the control field `status.controlfield.name` names.
- **Sync commands** — `presync.<type>.command` and `postsync.<type>.command` for `scheduled`,
  `manual` and `partial` — become the `commands` table. The command line is kept as written,
  and `%1` still stands for the project's defect file. See
  [Sync hooks](clients/excel-client.md#sync-hooks).
- **The trailing space of `defect.id.prefix`** is kept: `Bug ` stays `Bug `, so the defect
  after `Bug 0117` is created as `Bug 0118`.
- **Keys without an equivalent are listed** at the end of the run — the Excel wrapper's own
  sample file has none. See
  [Entries that were not carried over](#entries-that-were-not-carried-over).
- `excelFilePath` is resolved and written as an **absolute** path, relative to the directory
  `migrate` runs in. A relative path in the legacy file would otherwise be resolved against the
  service's working directory later, which is a different directory when it runs as a Windows
  service.

The only prompt is for the **service credentials**; everything else comes from the file.

#### What behaves differently from the old wrapper

| Topic | Old wrapper | Defect service |
| ----- | ----------- | -------------- |
| **`.xls` files** | Read and written. | Read only, and only as a decision: `fileType=.xls` needs `readonly = true`, otherwise the service does not start. To sync both ways, convert the workbooks — `migrate --xls-mode convert`, or [`migrate workbook --config`](cli.md#migrate-workbook) for a configuration that is already migrated. |
| **No transitions configured** | No status change was possible. | Every change is allowed. As soon as one transition is configured for a control field, only the configured ones are. |
| **Transitions** | Checked for the status field only. | Can be configured for any control field. |
| **Deleting a defect** | Not supported. | In an `.xlsx` workbook the defect's row is emptied and stays in place; with `delete_mode = "remove"` it is taken out. In a delimited file the row is taken out. |
| **Spaces around values** | Kept. | Removed when the file is read, so an update writes values back without them. |
| **Last-edited cell** | Written when a defect was created. | Written on every create and update, as a date cell in `.xlsx` files. |
| **References** | An empty list left the cell as it was. | An empty list empties the cell. |
| **User-defined attributes on create** | Not written when a defect was created. | Written together with the new defect. |
| **Empty header cells** | Left empty. | Filled with the field name when a mapped column has no header. |
| **Lock file** | In a `tmp/` subfolder. | `<defect file>.lock` next to the defect file. It is created on the first write and left in place. |
| **Reading** | Every read wrote the file back. | A read never changes the file. |
| **Login** | User name and password from TestBench were ignored. | They are checked against the service credentials (`set-credentials`). The Defect Manager login in TestBench has to match them. Serve the service over HTTPS when TestBench reaches it over a network; see [Basic Authentication needs TLS](configuration.md#authentication). |
| **Attribute TestBench sends that is not configured** | The defect was refused. | The defect is written without it, and a warning names the attribute. |
| **Timestamps** | Local time of the server. | The same: a value without a time zone is the local time of the machine running the service. |
| **Sync commands** | Any executable. | The script must be a `.bat`, `.sh` or `.exe` file. It is stopped after `timeout_seconds` (default 600). As before, a failed hook fails the sync. |
| **Where sync commands are set** | In `ExcelWrapper.properties` only. | In the service configuration, globally or per project (`[…client_config.projects.<name>.commands]`). A `<Project>.properties` file in the data folder containing a `presync.*` or `postsync.*` key is refused. |

:::tip[Per-project properties files]
A `<Project>.properties` file next to the project's data directory does not need migrating. The
Excel client reads it at runtime and accepts the legacy key spelling there too — see
[`<Project>.properties` beside the data](clients/excel-client.md#projectproperties-beside-the-data).
There is one exception: if the file sets `presync.*` or `postsync.*` commands, move them to the
project's `commands` table in `config.toml`. The service refuses sync hooks from project files.
:::


### Choosing the output path and the source type

| Option                  | Description                                                   | Default                          |
| ----------------------- | ------------------------------------------------------------- | -------------------------------- |
| `--from PATH`         | Legacy`.conf` or `.properties` file to convert (required) | —                               |
| `--path PATH`         | Configuration file to write                                   | `config.toml`                  |
| `--type [excel\|jira]` | Legacy source type                                            | detected from the file extension |

Pass `--type` when the file has been renamed and its extension no longer identifies the format:

```bash
# Write somewhere other than the working directory
testbench-defect-service migrate --from jira.conf --path /etc/defect-service/config.toml

# The extension no longer says which wrapper this is
testbench-defect-service migrate --from wrapper.txt --type jira
```

If the target file already exists you are asked to confirm, and the existing file is renamed to
`config.toml.backup` — timestamped when a backup is already present — before the new one is
written.


### After migrating

1. **Review the generated file.** It contains every option, including the defaults that were
   filled in, so it is worth reading once against the [Configuration](configuration.md)
   reference. Check `readonly` in particular.

   ```bash
   testbench-defect-service configure --view
   ```
2. **Adjust anything the legacy format could not express** — logging, SSL, `host` / `port`,
   per-project overrides and sync commands all take their defaults from the service model.
   The old wrapper accepted any login; the service checks HTTP Basic Authentication, which
   needs HTTPS as soon as TestBench reaches the service over a network — set `ssl_cert` and
   `ssl_key` or put a reverse proxy in front:

   ```bash
   testbench-defect-service configure
   ```
3. **Start the service** and check the log for a successful client initialization:

   ```bash
   testbench-defect-service start
   ```
4. **Reconnect TestBench.** Register the service in DMProxy under the unchanged service name,
   update the credentials in Defect Manager, reselect the project and trigger a
   synchronization. The full procedure is in
   [From the legacy Defect Service to the new service](#from-the-legacy-defect-service-to-the-new-service).


### Troubleshooting

| Message                                                                                   | Cause                                                                                                     | Fix                                                                                     |
| ----------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------- |
| `Cannot tell the legacy format of '<file>' from its extension.`                         | The file is neither`.conf` nor `.properties`.                                                         | Pass`--type jira` or `--type excel`.                                                |
| `<file> line <n>: expected 'key: value', got '<line>'`                                  | The line carries no separator. When it uses the other format's separator the message says so — usually a wrapper file migrated with the wrong `--type`. | Fix the line, comment it out with `#`, or pass the `--type` the message names. Nothing was written. |
| `<file> line <n>: '<key>' is set twice, to '<a>' and '<b>'.`                            | The legacy file gives one key two different values, so there is no telling which one to migrate. | Remove one of the two entries and run `migrate` again. |
| `Cannot convert the Jira .conf file: <field>: <message>`                                | A converted value is not valid for the client model.                                                      | Correct the named key in the legacy file and run`migrate` again. Nothing was written. |
| `Cannot convert the Excel .properties file: <field>: <message>`                         | The same, for the Excel model — usually a missing`excelFilePath` or an unsupported `fileType`.       | As above.                                                                               |
| `Jira authentication setup was cancelled` / `Service credentials setup was cancelled` | A prompt was aborted.                                                                                     | Re-run the command; the existing configuration was not touched.                         |
| The Jira extra is reported as missing                                                     | The Jira dependencies are not installed, so the authentication prompts cannot run.                        | `pip install "testbench-defect-service[jira]"`                                        |
| Defects are visible but cannot be changed                                                 | `readonly` is `true` — the Jira default, or the choice made for Excel.                                | Set`readonly = false` in the generated configuration (not possible for `.xls`).        |
| `The legacy configuration uses .xls workbooks, which this service can only read.`         | `migrate` ran without a terminal and `--xls-mode` was not given.                                          | Pass `--xls-mode readonly` or `--xls-mode convert`.                                      |
| `The legacy file does not say whether TestBench may write to the defect files (readOnly).` | `migrate` ran without a terminal, and neither `--readonly` nor the legacy `readOnly` says.               | Pass `--readonly true` or `--readonly false`.                                            |
| `file_type '.xls' needs an explicit decision` at startup                                  | A `.xls` project without `readonly`, globally or in `[projects.<name>]`.                                | Set `readonly = true`, or convert with `migrate workbook <folder> --config <file>`.      |

#### Entries that were not carried over

A legacy file may configure things the new client has no equivalent for. Those entries are
listed once every prompt is answered, immediately before the file is written:

```text
════════════════════════════════════════════════════════════
⚠️  2 legacy setting(s) were NOT carried over
════════════════════════════════════════════════════════════
  • jira.password
  • wrapper.class

Nothing in the new configuration reads them. The legacy file is unchanged,
so anything that still matters can be applied to the new file by hand.
════════════════════════════════════════════════════════════
```

Apart from those keys the migration is complete — nothing else was dropped silently.

#### Rolling back

The migration writes exactly one file. To go back, restore the `config.toml.backup*` file that
`migrate` created, or delete the generated configuration — the legacy `.conf` / `.properties`
file is untouched and can be migrated again at any time.

---

## Moving Jira credentials out of config.toml

Earlier versions of the configuration wizard wrote Jira credentials (password, token, OAuth secrets) into `config.toml`. The service now reads them from `.env`, from a `<VARIABLE>_FILE` secret file or, on Windows, from a DPAPI-encrypted `<VARIABLE>_DPAPI` variable (see [Credentials](clients/jira-client.md#credentials)).

Existing configuration files keep working: at start the service logs a warning for every credential it finds in `config.toml`. To move them:

1. **Stop the service.**
2. **Re-run the wizard** in the directory the service is started from, because the wizard writes `./.env` in the working directory:

   ```bash
   testbench-defect-service configure
   ```

   Confirm the reconfiguration. The wizard backs up `config.toml`, writes the credentials to `.env`, removes them from `config.toml` and prints `✓ Moved '<field>' out of the configuration file into .env (<VARIABLE>)`.
3. **Choose how to store the credentials** (Windows only):

   - **Encrypted for this Windows user** if the service runs under the account that runs the wizard.
   - **Encrypted for this machine** if the service runs under another account, e.g. as a [Windows service](windows-service-installation.md) under `LocalSystem`.
   - **Plain text** if you do not want encryption.

   See [Encrypted credentials on Windows](clients/jira-client.md#encrypted-credentials-on-windows-_dpapi) for what each choice means.
4. **Start the service** and check that the log no longer warns about credentials in the configuration file.
5. **Delete the backup** of `config.toml` once the service runs: it still contains the credentials in plain text.

If a credential is already set as `<VARIABLE>`, `<VARIABLE>_FILE` or `<VARIABLE>_DPAPI` when the wizard runs, the wizard does not prompt for it and leaves the existing value untouched. To replace a credential later, use [`set-client-credential`](cli.md#set-client-credential).

---

## See also

- [CLI reference for `migrate`](cli.md#migrate)
- [Legacy `.properties` configuration](clients/excel-client.md#legacy-properties-configuration) — running the Excel client directly off a `.properties` file, without converting it
- [TestBench Integration](testbench-integration.md) — wiring the migrated service into DMProxy
