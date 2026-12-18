import sys
from collections.abc import Callable
from functools import partial, wraps
from pathlib import Path
from ssl import SSLContext
from typing import ParamSpec, TypeVar

import click
from dotenv import find_dotenv, load_dotenv
from sanic import Sanic
from sanic.worker.loader import AppLoader

from testbench_defect_service import __title__, __version__
from testbench_defect_service.app import AppConfig, create_app
from testbench_defect_service.log import logger, setup_logging
from testbench_defect_service.utils.client_summary import log_client_summary
from testbench_defect_service.utils.conf_converter import (
    LEGACY_SOURCE_TYPES,
    XLS_MODES,
    ConfConversionError,
    convert_legacy_config,
)
from testbench_defect_service.utils.config import load_service_config, resolve_config_file_path
from testbench_defect_service.utils.config_wizard import (
    CREDENTIAL_STORAGES,
    backup_config_file,
    configure_client_only,
    configure_credentials_only,
    configure_service_only,
    run_full_wizard,
    set_client_credential,
    show_main_menu,
    view_current_config,
)
from testbench_defect_service.utils.wizard import BACK_KEY_HINT

P = ParamSpec("P")
R = TypeVar("R")


def cancellable(command: Callable[P, R]) -> Callable[P, R]:
    """End an interactive command on Ctrl+C, whichever prompt it is at.

    The wizard prompts let Ctrl+C through instead of treating it as an empty answer, so it
    lands here. Before, each optional field printed "Cancelled by user" and the wizard went
    on to the next one, with no way out short of answering every remaining prompt.
    """

    @wraps(command)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return command(*args, **kwargs)
        except KeyboardInterrupt:
            click.echo("\n\nConfiguration cancelled.")
            sys.exit(130)

    return wrapper


def print_service_banner():
    click.echo(rf"""  ______          __  ____                  __       ____  __  ___   _____                 _         
 /_  __/__  _____/ /_/ __ )___  ____  _____/ /_     / __ \/  |/  /  / ___/___  ______   __(_)_______ 
  / / / _ \/ ___/ __/ __  / _ \/ __ \/ ___/ __ \   / / / / /|_/ /   \__ \/ _ \/ ___/ | / / / ___/ _ \
 / / /  __(__  ) /_/ /_/ /  __/ / / / /__/ / / /  / /_/ / /  / /   ___/ /  __/ /   | |/ / / /__/  __/   version:
/_/  \___/____/\__/_____/\___/_/ /_/\___/_/ /_/  /_____/_/  /_/   /____/\___/_/    |___/_/\___/\___/    {__version__} 
                                                                                                     """)  # noqa: W291, E501


def print_wizard_banner():
    click.echo("╔════════════════════════════════════════════════════════╗")
    click.echo("║  TestBench Defect Service - Configuration Wizard       ║")
    click.echo("╚════════════════════════════════════════════════════════╝")
    click.echo(f"⌨️  {BACK_KEY_HINT}\n")


def tolerate_narrow_output_encoding() -> None:
    """Print characters the output encoding lacks as ``?`` instead of failing.

    The banners and the wizard print emoji. Redirected output on Windows (a pipe,
    a log file, a Windows service) is encoded in the ANSI code page, which has no
    emoji, so printing one raised UnicodeEncodeError.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")


@click.group()
@click.version_option(version=__version__, prog_name=__title__, message="%(prog)s %(version)s")
@click.pass_context
def cli(ctx):
    tolerate_narrow_output_encoding()
    ctx.max_content_width = 120
    # Search from the working directory, where the wizard writes .env; fall back to the
    # previous package-upward lookup (e.g. a service started from another directory).
    load_dotenv(find_dotenv(usecwd=True) or find_dotenv())


@click.command()
@click.option(
    "--path",
    "config_path",
    type=click.Path(dir_okay=False, writable=True, path_type=Path),
    metavar="PATH",
    default="config.toml",
    help="Path to the configuration file.",
)
@cancellable
def init(config_path: Path):
    """Initialize service configuration interactively."""
    print_wizard_banner()
    run_full_wizard(config_path)


@click.command()
@click.option(
    "--path",
    "config_path",
    type=click.Path(dir_okay=False, writable=True, path_type=Path),
    default="config.toml",
    help="Path to the app configuration file",
)
@click.option("--full", is_flag=True, help="Run full configuration wizard (skip menu)")
@click.option("--service-only", is_flag=True, help="Configure service settings only")
@click.option("--credentials-only", is_flag=True, help="Configure service credentials only")
@click.option("--client-only", is_flag=True, help="Configure client settings only")
@click.option("--view", is_flag=True, help="View current configuration")
@cancellable
def configure(  # noqa: PLR0911, PLR0913, C901
    *,
    config_path: Path,
    full: bool,
    service_only: bool,
    credentials_only: bool,
    client_only: bool,
    view: bool,
):
    """Create or update configuration files interactively."""
    print_wizard_banner()

    # Handle command flags (direct modes)
    if service_only:
        configure_service_only(config_path)
        return

    if credentials_only:
        configure_credentials_only(config_path)
        return

    if client_only:
        configure_client_only(config_path)
        return

    if view:
        view_current_config(config_path)
        return

    # Show menu if no flags specified
    if not full:
        mode = show_main_menu(config_path)
        if mode is None or mode == "quit":
            click.echo("\nConfiguration cancelled.")
            return

        if mode == "service":
            configure_service_only(config_path)
            return
        if mode == "credentials":
            configure_credentials_only(config_path)
            return
        if mode == "client":
            configure_client_only(config_path)
            return
        if mode == "view":
            view_current_config(config_path)
            return

    run_full_wizard(config_path)


@click.command()
@click.option(
    "--config",
    "config_path",
    type=click.Path(dir_okay=False, path_type=Path),
    metavar="PATH",
    help=("Path to the app config file  [default: config.toml]"),
)
@click.option(
    "--client-class",
    type=str,
    metavar="PATH",
    help="""Path or module string to the client class  \b
    [default: testbench_defect_service.clients.JsonlDefectClient]""",
)
@click.option(
    "--client-config",
    type=click.Path(dir_okay=False, path_type=Path),
    metavar="PATH",
    help="Path to the client config file  [default: client_config.toml]",
)
@click.option(
    "--host", type=str, metavar="HOST", help="Host to run the service on  [default: 127.0.0.1]"
)
@click.option(
    "--port", type=int, metavar="PORT", help="Port to run the service on  [default: 8000]"
)
@click.option(
    "--dev",
    is_flag=True,
    default=False,
    show_default=True,
    help="Run the service in dev mode (debug + auto reload)",
)
@click.option(
    "--ssl-cert",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    metavar="PATH",
    help="Path to SSL certificate file for HTTPS",
)
@click.option(
    "--ssl-key",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    metavar="PATH",
    help="Path to SSL private key file for HTTPS",
)
@click.option(
    "--ssl-ca-cert",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    metavar="PATH",
    help="Path to CA certificate file for client verification (optional)",
)
def start(  # noqa: PLR0913
    *,
    config_path: Path | None = None,
    client_class: str | None = None,
    client_config: Path | None = None,
    host: str | None = None,
    port: int | None = None,
    dev: bool = False,
    ssl_cert: Path | None = None,
    ssl_key: Path | None = None,
    ssl_ca_cert: Path | None = None,
):
    """Start the TestBench Defect Service."""
    app_name = __title__
    # Configure logging first: AppConfig logs credential warnings while it is built.
    setup_logging(load_service_config(resolve_config_file_path(config_path)).logging, debug=dev)
    app_config = AppConfig(
        config_path=config_path,
        client_class=client_class,
        client_config_path=client_config,
        host=host,
        port=port,
        debug=dev,
        ssl_cert=ssl_cert,
        ssl_key=ssl_key,
        ssl_ca_cert=ssl_ca_cert,
    )

    print_service_banner()

    factory = partial(create_app, app_name, app_config)
    loader = AppLoader(factory=factory)
    try:
        app = loader.load()
    except ImportError as e:
        raise click.ClickException(str(e)) from e

    logger.info("Starting %s v%s", app_name, __version__)
    log_client_summary(app_config)

    if not host:
        host = getattr(app.config, "HOST", None)
    if not port:
        port = getattr(app.config, "PORT", None)

    server_config = app_config.SERVER_CONFIG
    ssl_context = app_config.get_ssl_context()

    use_single_process = server_config.single_process
    if dev and use_single_process:
        logger.info(
            "Dev mode enabled: switching to multi-process mode to support auto-reload. "
            "Set 'server.single_process = false' explicitly to suppress this message."
        )
        use_single_process = False
    if getattr(sys, "frozen", False) and not use_single_process:
        logger.warning(
            "Auto-reload is not supported in the executable. Falling back to single-process mode."
        )
        use_single_process = True
    if isinstance(ssl_context, SSLContext) and not use_single_process:
        logger.warning(
            "mTLS (ssl_ca_cert) requires single-process mode. "
            "Ignoring 'single_process = false' and running in single-process mode."
        )
        use_single_process = True

    common_kwargs: dict = {
        "host": host,
        "port": port,
        "debug": app_config.DEBUG,
        "access_log": True,
        "ssl": ssl_context,
        "motd": False,
        **server_config.run_kwargs,
    }

    try:
        if use_single_process:
            app.run(**common_kwargs, single_process=True)
        else:
            app.prepare(**common_kwargs, dev=dev)
            Sanic.serve(primary=app, app_loader=loader)
    except Exception as e:
        raise click.ClickException(f"Server could not start: {e}") from e


@click.command()
@click.option(
    "--path",
    "config_path",
    type=click.Path(dir_okay=False, writable=True, path_type=Path),
    metavar="PATH",
    default="config.toml",
    help="Path to the app config file",
)
@click.option("--username", type=str, help="Username (prompts if not provided)")
@click.option("--password", type=str, help="Password (prompts if not provided)")
@cancellable
def set_credentials(config_path, username, password):
    """Set credentials for the TestBench Defect Service."""
    configure_credentials_only(config_path, username=username, password=password)


@click.group(invoke_without_command=True)
@click.option(
    "--from",
    "legacy_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    metavar="PATH",
    help="Path to the legacy .conf / .properties file to convert",
)
@click.option(
    "--path",
    "config_path",
    type=click.Path(dir_okay=False, writable=True, path_type=Path),
    metavar="PATH",
    default="config.toml",
    help="Path to the app config file to write",
)
@click.option(
    "--type",
    "source_type",
    type=click.Choice(sorted(set(LEGACY_SOURCE_TYPES.values()))),
    help="Legacy source type  [default: detected from the file extension]",
)
@click.option(
    "--readonly",
    type=click.BOOL,
    default=None,
    metavar="true|false",
    help="Whether TestBench may not write to the defect source. Overrides the legacy file; "
    "asked for when an Excel file does not say.",
)
@click.option(
    "--xls-mode",
    type=click.Choice(XLS_MODES),
    default=None,
    help="For .xls workbooks, which can only be read: keep them read-only, or convert them "
    "to .xlsx to sync both ways. Asked for when not given.",
)
@click.pass_context
@cancellable
def migrate(  # noqa: PLR0913
    ctx: click.Context,
    legacy_path: Path | None,
    config_path: Path,
    source_type: str | None,
    readonly: bool | None,
    xls_mode: str | None,
):
    """Convert a legacy configuration, or run a migration subcommand.

    Without a subcommand this converts a legacy .conf/.properties file into a TOML
    configuration. The conversion runs to completion before anything is written, so
    cancelling one of its prompts leaves an existing configuration exactly as it was.
    """
    if ctx.invoked_subcommand is not None:
        return

    # --from is only mandatory for the bare `migrate`; a subcommand must not demand it.
    if legacy_path is None:
        raise click.UsageError("Missing option '--from'.", ctx=ctx)

    print_wizard_banner()

    try:
        converted = convert_legacy_config(
            legacy_path,
            source_type,
            readonly=readonly,
            xls_mode=xls_mode,  # type: ignore[arg-type]  # click.Choice of XLS_MODES
        )
    except ConfConversionError as e:
        raise click.ClickException(str(e)) from e

    # Converting only adds .xlsx copies, so it goes first: if it fails, the existing
    # configuration and the .xls workbooks are exactly as they were.
    results = []
    if converted.workbooks_to_convert is not None:
        from testbench_defect_service.clients.excel.xls_converter import (  # noqa: PLC0415
            ConversionStatus,
        )

        results = _convert_workbooks(converted.workbooks_to_convert)
        if any(r.status is ConversionStatus.FAILED for r in results):
            raise click.ClickException(
                "Not every .xls workbook could be converted, so the configuration was not "
                "written and no workbook was set aside. Fix the workbooks above and run "
                "migrate again, or choose --xls-mode readonly."
            )

    if not backup_config_file(config_path):
        if results:
            click.echo("The .xlsx copies stay beside the .xls workbooks.")
        return

    config_path.write_text(converted.toml, encoding="utf-8")
    click.echo(f"\n✓ Created {config_path.name}")

    todo = ["Review the generated configuration file"]
    if results:
        from testbench_defect_service.utils import workbook_migration  # noqa: PLC0415

        # The generated configuration already says .xlsx; only project files may not.
        migration = workbook_migration.finish_migration(results, [])
        todo.extend(_workbook_todo(results, migration, config_files=[]))
    todo.append("Start the service with: testbench-defect-service start")
    _echo_todo(todo)


@migrate.command("workbook")
@click.argument("path", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--config",
    "config_files",
    multiple=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    metavar="PATH",
    help="Configuration file of the Excel client (TOML or .properties) whose file_type is "
    "switched from .xls to .xlsx. Can be given more than once.",
)
@click.pass_context
def migrate_workbook(ctx: click.Context, path: Path, config_files: tuple[Path, ...]):
    """Convert legacy .xls workbooks to .xlsx.

    PATH is a single .xls file or a folder, which is searched recursively. Each workbook
    is written as a sibling .xlsx file; one whose .xlsx already exists is left alone.

    With --config, the configuration is switched to .xlsx as well - including the
    <Project>.properties files beside the workbooks - and each converted workbook is
    renamed to .xls.bak. Nothing is switched or renamed if any workbook fails.

    Requires Windows with Microsoft Excel, installed via the `convert` extra.
    """
    # Imported here so `start` keeps working without the excel/convert extras installed.
    from testbench_defect_service.clients.excel import xls_converter  # noqa: PLC0415
    from testbench_defect_service.utils import workbook_migration  # noqa: PLC0415

    results = _convert_workbooks(path)
    if not results:
        return

    if any(r.status is xls_converter.ConversionStatus.FAILED for r in results):
        if config_files:
            click.echo(
                "\nNot every workbook was converted, so the configuration was not switched "
                "and no workbook was set aside."
            )
        ctx.exit(1)

    migration = None
    if config_files:
        migration = workbook_migration.finish_migration(results, config_files)
    todo = _workbook_todo(results, migration, config_files=list(config_files))
    todo.append("Restart the service")
    _echo_todo(todo)


def _convert_workbooks(path: Path) -> list:
    """Convert the `.xls` workbooks at *path* and print what became of each."""
    from testbench_defect_service.clients.excel import xls_converter  # noqa: PLC0415

    sources = xls_converter.find_xls_files(path)
    if not sources:
        click.echo(f"No .xls workbooks found in '{path}'.")
        return []
    click.echo(f"Found {len(sources)} .xls workbook(s). Starting Microsoft Excel...")
    click.echo()
    try:
        with xls_converter.excel_application() as excel:
            results = xls_converter.convert_workbooks(path, excel)
    except xls_converter.XlsConversionError as e:
        raise click.ClickException(str(e)) from e

    _report_conversion(results, path)
    return results


def _workbook_todo(results, migration, config_files: list[Path]) -> list[str]:
    """What is left to do by hand after the workbooks were converted."""
    from testbench_defect_service.clients.excel.xls_converter import (  # noqa: PLC0415
        ConversionStatus,
    )

    todo = []
    if migration is None:
        todo.append(
            'Set file_type = ".xlsx" in the Excel client configuration, and in any '
            "<Project>.properties that sets fileType - or run this command again with "
            "--config <file>. The service reads the .xls workbooks until then."
        )
        todo.append("Remove or archive the .xls workbooks once the service reads the .xlsx files")
    else:
        for config_file in config_files:
            if config_file not in migration.switched:
                todo.append(
                    f"{config_file.name} sets no file_type of .xls: check which file type it "
                    "configures"
                )
        for config_file in migration.still_readonly:
            todo.append(
                f"{config_file.name} still sets readonly = true: set it to false so "
                "TestBench can write back"
            )
        for source, reason in migration.not_set_aside:
            todo.append(f"Set aside {source.name} by hand ({reason})")
    skipped = [r for r in results if r.status is ConversionStatus.SKIPPED]
    if skipped:
        names = ", ".join(r.source.name for r in skipped)
        todo.append(
            f"Check {names}: an .xlsx file already existed, so it was not converted and "
            "the .xls was left in place. Make sure the .xlsx holds the current defects"
        )
    todo.append("Change scripts and sync hooks that open the .xls workbooks to the .xlsx files")
    return todo


def _echo_todo(todo: list[str]) -> None:
    click.echo("\nStill to do:")
    for number, step in enumerate(todo, 1):
        click.echo(f"  {number}. {step}")
    click.echo()


def _display_name(source: Path, root: Path) -> str:
    """Name *source* relative to the searched folder.

    A tree usually holds the same workbook name in several folders, so a bare file name
    would not say which one a line is about. A single file is its own root, which would
    make it relative to itself and report as ".".
    """
    if root.is_file():
        return source.name
    try:
        return str(source.relative_to(root))
    except ValueError:
        return source.name


def _report_conversion(results, root: Path):
    """Print one line per workbook, then a tally."""
    from testbench_defect_service.clients.excel.xls_converter import (  # noqa: PLC0415
        ConversionStatus,
    )

    tally = dict.fromkeys(ConversionStatus, 0)
    for result in results:
        tally[result.status] += 1
        name = _display_name(result.source, root)
        # Deliberately ASCII: Windows' cp1252 console cannot encode ✓/→, and a
        # UnicodeEncodeError here would lose the report of work already done.
        if result.status is ConversionStatus.CONVERTED:
            click.echo(f"  converted: {name} -> {result.target.name}")
        elif result.status is ConversionStatus.SKIPPED:
            click.echo(f"  skipped:   {name} ({result.detail})")
        else:
            click.echo(f"  failed:    {name}: {result.detail}")

    click.echo()
    click.echo(
        f"{tally[ConversionStatus.CONVERTED]} converted, "
        f"{tally[ConversionStatus.SKIPPED]} skipped, "
        f"{tally[ConversionStatus.FAILED]} failed"
    )


@click.command()
@click.argument("variable", required=False)
@click.option(
    "--path",
    "config_path",
    type=click.Path(dir_okay=False, path_type=Path),
    metavar="PATH",
    default="config.toml",
    help="Path to the app config file",
)
@click.option(
    "--storage",
    type=click.Choice(CREDENTIAL_STORAGES),
    help="How to store the value in .env: plain text, or encrypted with Windows DPAPI for "
    "the current user or for this machine  [default: asks on Windows, plain elsewhere]",
)
@cancellable
def set_client_credential_command(variable: str | None, config_path: Path, storage: str | None):
    """Set or replace a client credential (e.g. JIRA_PASSWORD) in .env.

    VARIABLE is the credential's environment variable; it is asked for if omitted.
    The value is always prompted for, never passed on the command line.
    """
    set_client_credential(config_path, variable, storage)


cli.add_command(init)
cli.add_command(configure)
cli.add_command(set_credentials)
cli.add_command(set_client_credential_command, name="set-client-credential")
cli.add_command(migrate)
cli.add_command(start)

if __name__ == "__main__":
    cli()
