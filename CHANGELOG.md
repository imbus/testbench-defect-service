# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
------------------------------------------------

## Unreleased

### Fixed
- Commands no longer fail with `UnicodeEncodeError` on Windows when their output is
  redirected (to a file, a pipe or a Windows service log): characters the output encoding
  lacks, such as the emoji in the banners and the wizard, are printed as `?`.
- `migrate` on Linux keeps a Windows path from a legacy configuration, such as
  `excelFilePath=C:\defects`, as written instead of turning it into `<current directory>/C:\defects`.

---
## [1.0.0][1.0.0] 17.12.2026

Brings the Excel client in line with the legacy DMProxy Excel connector it replaces.
### Added

- Excel client: `system_version` (legacy `systemVersion`, now carried over by `migrate`).
  When set, TestBench describes the system as `<system_name> - <system_version>`, as with
  the legacy connector.
- Excel client: creating a defect past the last row of an `.xlsx` worksheet (1 048 576)
  fails with an error instead of writing a workbook Excel cannot open, and the last 36 rows
  add a warning - the margin the legacy connector used for `.xls`.
- **`migrate workbook`** — a new subcommand that converts legacy `.xls` defect
  workbooks into `.xlsx`. The Excel client reads `.xls` but refuses to write to
  it, so a defect can only be created or updated once the workbook has been
  converted. Pass a single file or a folder, which is searched recursively; each
  workbook is written as an `.xlsx` beside the original, leaving the `.xls`
  untouched. A workbook whose `.xlsx` already exists is skipped rather than
  overwritten, so re-running over a folder is safe, and one workbook Excel
  cannot open no longer stops the rest of the batch. The conversion drives an
  installed Microsoft Excel through COM automation so that formatting, column
  widths and formulas survive, and therefore requires Windows with Excel and the
  new optional extra: `pip install "testbench-defect-service[convert]"`.
- Excel client: the legacy keys `presync.<type>.command` / `postsync.<type>.command` and
  `status.controlfield.name` are read, from a `.properties` file and by `migrate`.
- Excel client: creating a defect fails with an error when the next number no longer fits
  into `defect_id_digit_numbers`, instead of handing out a longer ID.
- Excel client: `escape_formulas` (default `true`). See Security.
- Sync hooks: `commands.timeout_seconds` (default 600). A hook still running then is
  stopped together with every process it started, and the sync fails.
- Sync hooks: what a hook prints to stdout and stderr is written to the log, shortened to
  4000 characters per stream.
- **Excel client** — a new backend that reads and writes defects directly from
  spreadsheet and delimited files (`.xlsx`, `.xls`, `.csv`, `.tsv`, `.txt`)
  instead of from a defect tracker. Each project is a subdirectory under
  `excel_file_path`, one row is one defect, and every defect field is mapped to a
  1-based column number — so a spreadsheet that is already in use can be
  synchronized without changing its layout. The client is optional: install it
  with `pip install "testbench-defect-service[excel]"`. It is not bundled in the
  ready-to-use executable, and the service refuses to start if it is configured
  without the extra. Legacy `.xls` files are read-only; set `readonly = true` for
  those projects.
- Excel client: control fields (status, priority, classification, …) that carry
  their own allowed values and transition rules, so an invalid status change is
  rejected before it is written to the file.
- Excel client: user-defined attributes mapped to their own columns, including
  boolean columns with configurable true/false values.
- Excel client: defect IDs generated with a configurable prefix, starting value
  and zero padding. Duplicate or ambiguous IDs in a file are reported instead of
  a row being picked silently.
- Excel client: write buffering, and file locking so that two concurrent
  synchronizations cannot corrupt a file another writer holds.
- Excel client: per-project overrides, either as `[projects.<name>]` sections in
  `config.toml` or as a `<Project>.properties` file placed beside the project's
  data.
- Excel client: pre- and post-sync command hooks, matching those of the Jira and
  JSONL clients.
- Excel client: legacy DMProxy `.properties` files are read directly, so an
  existing connector configuration can be pointed at instead of rewritten.
- `migrate` command to convert a legacy `.conf` (Jira) or `.properties` (Excel)
  wrapper configuration into a TOML configuration file. The converted values are
  validated against the client models, the authentication settings and service
  credentials the legacy formats never carried are asked for interactively, and an
  existing configuration file is backed up before being replaced.

### Fixed

- Excel client: a project can no longer switch change timestamps on or off by overriding
  `lastedit_column_no` with or against `0`. TestBench asks once for the whole client whether
  defects carry timestamps, so such a project either had its dates ignored or got the current
  time on every sync, which won over every change made in TestBench. A `[projects.<name>]`
  block doing so is rejected at startup, a `<Project>.properties` file when it is read.
- Excel client: the default `attributes` no longer list `isOpen`, a field the client never
  produces. The default is now `["title", "status"]`.
- Excel client documentation: omitting `worksheet_name` uses the first visible sheet without
  a warning; only a missing or hidden named sheet is warned about.
- Excel client: an update no longer cuts text longer than 255 characters in the file. Such
  text reaches TestBench shortened to 252 characters plus `...`; sent back unchanged, it
  used to replace the full text in the cell.
- `.properties` files are read the way `java.util.Properties` read them, by `migrate` and by
  the service alike. `migrate` had its own parser: it ignored `\` escapes, so
  `C:\\scripts\\export.bat` migrated as written while the service read
  `C:\scripts\export.bat`. It also read UTF-8 and stopped with a traceback on an
  ISO-8859-1 umlaut. The service read in the system's encoding. Both now read ISO-8859-1,
  as Java did, unless the file is valid UTF-8.
- Excel client: `controlFields` and `<field>.value` are split at `separator`, as the
  legacy connector split them. With `separator=;` there were silently no control fields.
- Excel client: a control field listed in `controlFields` without `<field>.columnNo` is an
  error that names it, at startup and in `migrate`. It used to disappear without a word.
- Excel client: legacy transitions between states with a `-` in their name
  (`In-Progress-Done`) are read correctly. A value that fits no pair of states, or more
  than one, is an error instead of being skipped or split at the first `-`.
- Excel client: in a `.csv`, `.tsv` or `.txt` file, a blank line no longer makes an update
  or delete hit the wrong defect. With data from line 3 and line 2 blank, deleting the
  first defect deleted the second one. Blank lines now count as lines everywhere, as they
  do in `.xlsx` files, and every write keeps them instead of removing all blank lines from
  the file. A short row keeps its length and the file keeps its line endings.
  If a file has blank lines above the header, `defects_data_header_line` and
  `defects_data_starting_line` must now count them.
- Excel client: a control field with an empty `values` list accepts any value, as in the
  legacy connector. Before, every create and update was rejected.
- Excel client: a boolean attribute cell matches `trueValue` / `falseValue` regardless of
  case and surrounding spaces, and a real Excel `TRUE` / `FALSE` cell is read as such. A
  cell such as `Yes` used to be reported as unknown when the label was `yes`.
- Excel client: an attribute that TestBench sends without a value no longer clears its
  cell on update. An empty value still clears it.
- Excel client: in an `.xlsx` file, a plain number written to a numeric column stays a
  number instead of becoming text that Excel flags and does not sum.
- Excel client: boolean attributes without `trueValue` / `falseValue` now use `true` /
  `false` as documented. Before, `true` was written as an empty cell and every cell was
  read as `false`.
- Excel client: existing IDs are recognised across whitespace between prefix and number,
  so a file numbered `Bug 0117` no longer starts over at 1 when the prefix is `Bug`.
- `migrate`: the trailing space of `defect.id.prefix=Bug ` survives the conversion.
  Trimmed, the defect after `Bug 0117` was created as `Bug0118`.
- `migrate`: sync commands and `status.controlfield.name` are carried over instead of
  being reported as lost.
- A defect that could not be created in Jira no longer aborts the whole
  synchronization. The response carried `value: ""` on failure, which TestBench
  read as a successful creation with an empty ID and rejected with its non-empty
  ID assertion. The field is now `null` when no defect was created.
- The Jira legacy-configuration prompts no longer restart forever. The server URL was
  missing from the prompted field set while the collected answers were validated
  against the whole `JiraDefectClientConfig`, in which it is the only required field,
  so validation always failed with `server_url: Field required` and the wizard's retry
  loop could never terminate. The server URL is now prompted for and pre-filled from
  the legacy `jira.baseUri` entry.
- An empty row in an Excel or delimited defect file no longer fails the whole
  file. Empty rows are skipped with a single import warning per synchronization
  and are preserved in the file when defects are created, updated or deleted.
- Blank boolean UDF cells are reported as unset instead of being coerced to the
  configured `falseValue`.

---

## [0.3.3][0.3.3] 10.12.2026

### Added

- Jira credentials can be read from secret files: every credential environment variable
  (`JIRA_PASSWORD`, `JIRA_BEARER_TOKEN`, `JIRA_OAUTH2_CLIENT_SECRET`,
  `JIRA_OAUTH1_ACCESS_TOKEN`, `JIRA_OAUTH1_ACCESS_TOKEN_SECRET`, `JIRA_OAUTH1_KEY_CERT`)
  accepts a `<VARIABLE>_FILE` variant naming a file that holds the value.
- Jira credentials can be stored encrypted on Windows: every credential environment
  variable accepts a `<VARIABLE>_DPAPI` variant holding the value encrypted with the
  Windows Data Protection API (DPAPI). On Windows the configuration wizard asks whether
  to store credentials encrypted for the current user, encrypted for the machine, or as
  plain text.
- `set-client-credential` CLI command to set or replace a client credential in `.env`
  (plain text or DPAPI-encrypted), e.g. to rotate the Jira password.
- Jira: per-TestBench-project defect JQL. A new `itb_projects` table, keyed by the
  TestBench project name, sets a `defect_jql` that takes precedence over the Jira project
  and the global `defect_jql`. Useful when several TestBench projects sync against the
  same Jira project but need to see different issues.
- Migration page in the documentation: the procedure for migrating from the legacy
  Defect Service moved there from TestBench Integration, and it describes how to move
  Jira credentials out of `config.toml`.

### Changed

- The configuration wizard stores every Jira credential in `.env` instead of
  `config.toml`, and moves credentials found in an existing `config.toml` into `.env`.
- A credential set in the environment or a `_FILE` now overrides the value in
  `config.toml`; a credential found in `config.toml` logs a warning at start.
- The service refuses to start when a `_FILE` cannot be read or is empty, when a `_DPAPI`
  value cannot be decrypted, or when more than one of `<VARIABLE>`, `<VARIABLE>_FILE` and
  `<VARIABLE>_DPAPI` is set. The message names the variable (and the file path), never
  the value.
- `.env` is now looked up from the working directory first (then the installation
  directory as before).
- The wizard no longer pre-fills an existing credential into the masked prompt: press
  Enter to keep it, or type a new value to replace it.
- Re-running the wizard with a credential supplied through `<VARIABLE>_FILE` keeps the
  other existing settings as prompt defaults.
- The wizard asks for the OAuth2 refresh token with a masked prompt.

### Fixed

- Jira: `projects.<name>.defect_jql` was ignored when fetching defects and the global
  `defect_jql` was always used. The per-project value is honoured now.
- Jira: a rejected login that Jira answered with an HTML error page put that page twice
  into the error message. Connection failures now carry a one-line reason: the page's
  `<title>` for an HTML response, otherwise the first line of the error text (at most
  200 characters).
- The service failed to start with `Route already registered: docs/openapi.json [GET]`
  when an installation upgraded in place still had the old `sanic-ext` package
  installed. Sanic no longer loads `sanic-ext` automatically.

### Security

- `.env` and the OAuth2 token cache (`tmp/oauth2_tokens.toml`) are created readable and
  writable by the owner only on Linux and macOS.

---

## [0.3.2][0.3.2] 23.11.2026

### Added

- Support for Python 3.14 and 3.15.

### Changed

- Python 3.11 is now the minimum supported version.

### Fixed

- Installing with pip on Python 3.15 for Windows failed without Microsoft C++
  Build Tools, because PyYAML has no Python 3.15 wheel and its source build needs
  a C compiler. PyYAML is no longer a dependency: the Swagger UI and OpenAPI spec
  under `/docs` are now served by the service itself instead of `sanic-ext`, and
  `pre-commit` (which needs PyYAML) is left out of the `dev` extra on Python 3.15.
  Install it separately there, for example with `pipx install pre-commit`.

### Removed

- Support for Python 3.10.
- The `sanic-ext` dependency, including its automatic `HEAD`/`OPTIONS` handlers.
- The `tomli` dependency: the service uses `tomllib` from the standard library.

---

## [0.3.1][0.3.1] 11.11.2026

### Fixed

- Jira: creating or updating an issue wrote every user-defined field the defect
  carried, including fields not configured for synchronization in TestBench. Only
  the user-defined fields configured for synchronization are written now.
- Jira: a defect without a title or description was synced with the literal text
  `None` as the Jira summary or description. Both now map to an empty string.

---

## [0.3.0][0.3.0] 30.07.2026

### Added

- OAuth2 2LO (service account) authentication for the Jira backend, using the
  `client_credentials` grant. The access token is minted from the client
  id/secret alone — no refresh token, no user authorization — and kept in memory
  (re-minted on expiry, never written to disk).
- Jira: OAuth 2.0 3LO support for Jira Data Center — automatic Data Center
  detection, token requests against `{server_url}/rest/oauth2/1.0/token`
  (form-encoded, PKCE authorization-code exchange in the setup wizard), and
  API requests sent directly to the configured server URL instead of the
  Atlassian gateway.
- Jira: OAuth 2.0 2LO (client_credentials) support for Jira Data Center —
  tokens are minted directly from `{server_url}/rest/oauth2/1.0/token`
  (form-encoded) when no Atlassian Cloud ID is found. Note that vanilla Jira
  Data Center only offers authorization-code flows; the instance must provide
  the `client_credentials` grant (e.g. via a marketplace app).
- Jira: the short `auth_type` values `"oauth2 2LO"` and `"oauth2 3LO"` are
  accepted as aliases for the descriptive long forms.

### Changed

- Split the Jira `auth_type` OAuth2 option into
  `"oauth2 2LO (service account)"` and `"oauth2 3LO (user account)"` (previously
  a single `"oauth2"` value), and updated the client, wizard, and validation to
  recognize both flows.
- OAuth2 access tokens are now held in memory only and are never written to
  `tmp/oauth2_tokens.toml`. Only the 3LO refresh token is persisted to disk.
- Split the Jira `auth_type` OAuth2 option into
  `"oauth2 2LO (service account)"` and `"oauth2 3LO (user account)"` (previously
  a single `"oauth2"` value), and updated the client, wizard, and validation to
  recognize both flows.
- OAuth2 access tokens are now held in memory only and are never written to
  `tmp/oauth2_tokens.toml`. Only the 3LO refresh token is persisted to disk.

---

## [0.2.0][0.2.0] - 2026-07-27

### Added

- OAuth2 authentication support for the Jira backend, including client ID/secret
  configuration, refresh token handling, and token cache management.
- Setup wizard for retrieving and storing Jira OAuth2 tokens during
  configuration.
- Extended defect creation via `create_extended_defect_from_issue`.
- `site_url` parameter for defect creation to generate correct permalinks and
  attachment URLs.
- Reporter field mapping when creating and updating Jira issues.
- Migration procedure and documentation for transitioning from the previous
  Defect Service architecture (including reuse of existing DMProxy configuration
  values).
- Troubleshooting guidance for Jira synchronization issues related to
  permissions.

### Changed

- Refactored error handling in `JiraDefectClient`; introduced
  `JiraConnectionError` to preserve HTTP status codes and improve error
  messaging.
- OAuth2 client ID and secret are now required; runtime client credentials can
  override cached token values.
- Renamed `fetch_all_custom_fields` to `get_all_project_fields` for clarity.
- `fetch_project_issue_fields` now falls back to the `createmeta` endpoint for
  improved reliability.
- Default name in `JiraDefectClientConfig` changed to `DefectService`.
- Documentation clarifications, formatting, and consistency improvements.

### Removed

- Deprecated `_connect_old` method from `JiraClient`.
- Control fields from defect mapping, streamlining the mapping logic.
- Duplicate attributes.

## [0.1.0][0.1.0] - 2026-04-20

### Added

- Initial release of TestBench Defect Service.
- REST API for managing defects backed by Jira or JSONL (file-based) clients.
- Interactive configuration wizard (`testbench-defect-service init`).
- HTTP Basic Authentication for API access.
- OpenAPI / Swagger UI documentation served at `/docs`.
- Pre/post sync command hooks.
- Support for multiple projects from a single service instance.
- CLI entry point (`testbench-defect-service`) with `init`, `start`, and `set-credentials` commands.
- `jira` optional dependency group for Jira backend support.

[1.0.0]: https://github.com/imbus/testbench-defect-service/releases/tag/v1.0.0
[0.3.3]: https://github.com/imbus/testbench-defect-service/releases/tag/v0.3.3
[0.3.2]: https://github.com/imbus/testbench-defect-service/releases/tag/v0.3.2
[0.3.1]: https://github.com/imbus/testbench-defect-service/releases/tag/v0.3.1
[0.3.0]: https://github.com/imbus/testbench-defect-service/releases/tag/v0.3.0
[0.2.0]: https://github.com/imbus/testbench-defect-service/releases/tag/v0.2.0
[0.1.0]: https://github.com/imbus/testbench-defect-service/releases/tag/v0.1.0
