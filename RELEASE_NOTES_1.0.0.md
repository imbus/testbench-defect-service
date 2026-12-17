# TestBench Defect Service 1.0.0

The Excel client now replaces the legacy DMProxy Excel connector: it follows the old
connector's rules, reads its configuration, and can convert its `.xls` workbooks. This release
also makes writing to Excel files safer and the configuration wizard easier to use.

**Upgrading? Read [Breaking changes](#breaking-changes) first.** Most of them concern the Excel
client. Two affect everyone: a failed sync hook now fails the sync, and `migrate` behaves
differently for Excel configurations.

## Highlights

### Excel client

- **Writes touch only the affected row.** Dates, numbers and formatting in the rest of the
  workbook stay as they are. The file is replaced in one step, so a failed write leaves it intact.
- **Legacy configurations work as before.** `.properties` files are read the way the Java
  connector read them, including escapes, umlauts, list separators and transitions between states
  with a `-` in their name.
- **Problems are reported.** Invalid rows, mismatched ID settings and forbidden status
  changes now show up as errors that name the cause.

### Migration from the legacy connector

- **`migrate workbook`** converts `.xls` workbooks to `.xlsx`, for one file or a whole folder, and
  keeps formatting, column widths and formulas. Macros are lost. With `--config` it also switches
  the configuration to `.xlsx`. Requires Windows with Microsoft Excel.
- **`migrate --xls-mode readonly|convert`** decides what happens to `.xls` workbooks while a
  legacy configuration is converted.
- Sync commands, the system version and the status control field are now carried over.

### Configuration wizard

- **Ctrl+B** goes back to the previous question.
- **Ctrl+C** ends the wizard at any prompt.
- Allowed status transitions are picked with checkboxes, and existing entries are listed with
  their values when you edit them.

### Sync hooks

- Hooks accept their own arguments. The Excel client replaces `%1` with the path of the defect file.
- Hooks stop after `commands.timeout_seconds` (default 600), and their output is written to the log.

## Security

- **No formula injection:** values from TestBench are never written to Excel files as live
  formulas (CWE-1236). In delimited files, risky values get a leading `'`, which is removed again
  on reading. `escape_formulas = false` switches this off for delimited files.
- **File permissions are kept** when a defect file is written.
- **Sync hooks in the data folder are refused,** so write access to the data is no longer enough
  to run scripts under the service account.

## Breaking changes

### All clients

| Change | What to do |
| ------ | ---------- |
| A failed sync hook fails the sync (`424 Failed Dependency`). Before, the sync went on. | Make sure your hooks exit with code 0 on success. |

### Excel client

| Change | What to do |
| ------ | ---------- |
| `file_type = ".xls"` needs `readonly = true`; otherwise the service does not start. | Set `readonly = true`, or convert with `migrate workbook <folder> --config <file>`. |
| `file_type` accepts only `.xlsx`, `.xls`, `.csv`, `.tsv` and `.txt`. | Correct other values. |
| `presync.*` and `postsync.*` in a `<Project>.properties` file are refused. | Move them to `[…projects.<name>.commands]` in the service configuration. |
| `simple_date_format` is read as a full Java pattern. Unsupported letters stop the service at startup. | Check the pattern, and put literal text in `'…'`. |
| Rows with a malformed ID, an invalid or empty control field, or no valid last-edited date are skipped with an error. | Check the protocol after the first sync and correct the rows. |
| A create or update that leaves a required text attribute empty is refused. | Fill the attribute, or make it optional. |
| `migrate` asks whether TestBench may write, instead of defaulting to read-only. | In scripts, pass `--readonly true\|false` and, for `.xls`, `--xls-mode`. |

## Upgrading

1. Back up your configuration and defect files.
2. Work through the breaking changes above.
3. Install the new version:

   ```bash
   pip install --upgrade "testbench-defect-service[excel]"
   ```

   Use `[jira]` for the Jira client, and add `convert` for `migrate workbook`.
4. Start the service and check the startup log. It names the data source and whether it is
   read-only.

**Coming from 0.4.0 with the Excel client?** Also note:

- Run one full synchronization right after the upgrade. Timestamps are now local time instead of
  UTC, so until then changes can be missed.
- Deleting a defect from an `.xlsx` workbook now empties its row instead of removing it. Set
  `delete_mode = "remove"` for the old behaviour.
- In delimited files, blank lines above the header now count in `defects_data_header_line` and
  `defects_data_starting_line`.

**Coming from 0.4.0 or from 0.3.1 and earlier?** Python 3.11 is now the minimum version; 3.11 to
3.15 are supported. You also get encrypted Jira credentials on Windows and credentials from
secret files, both added in 0.3.3.

## More information

- [Full changelog](https://github.com/imbus/testbench-defect-service/blob/main/CHANGELOG.md)
- [Documentation](https://imbus.github.io/testbench-ecosystem-documentation/testbench-defect-service/intro)
