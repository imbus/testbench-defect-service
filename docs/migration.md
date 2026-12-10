---
sidebar_position: 8
title: Migration
---
# Migration

This page covers two migrations:

- [From the legacy Defect Service to the new service](#from-the-legacy-defect-service-to-the-new-service): switch TestBench from the previous Defect Service setup to `testbench-defect-service` without losing synchronization.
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
