"""Comandos Click determinísticos para remediação de dependências (`harness deps ...`)."""

import json
from pathlib import Path

import click

from harness_state.deps_fix import run_dependabot_fix_alert

__all__ = ["deps_fix_alert_cmd", "deps_group"]


@click.group(name="deps")
def deps_group() -> None:
    """Remediação determinística de alertas de dependências (Dependabot)."""


@deps_group.command(name="fix-alert")
@click.option(
    "--repo-dir",
    type=click.Path(path_type=Path),
    required=True,
    help="Diretório local do repositório spoke alvo.",
)
@click.option("--package", required=True, help="Nome do pacote vulnerável.")
@click.option(
    "--ecosystem",
    required=True,
    help="Ecossistema do alerta (`pip`, `uv`, `npm`, `go`).",
)
@click.option(
    "--patched-version",
    required=True,
    help="Versão mínima corrigida reportada pelo Dependabot.",
)
@click.option(
    "--alert-number",
    type=int,
    required=True,
    help="Número do alerta Dependabot no GitHub.",
)
@click.option("--advisory-id", default="", help="Identificador CVE ou GHSA opcional.")
@click.option("--alert-url", default="", help="URL HTML do alerta no GitHub.")
@click.option("--manifest-path", default="", help="Caminho relativo do manifesto.")
@click.option("--base-branch", default="main", show_default=True, help="Branch base.")
@click.option(
    "--spec-hub-dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Diretório opcional do spec-hub para validar restrições do manifesto.",
)
@click.option(
    "--repo-slug",
    default="",
    help="Slug `owner/repo` opcional para validar restrições do manifesto.",
)
def deps_fix_alert_cmd(
    repo_dir: Path,
    package: str,
    ecosystem: str,
    patched_version: str,
    alert_number: int,
    advisory_id: str,
    alert_url: str,
    manifest_path: str,
    base_branch: str,
    spec_hub_dir: Path | None,
    repo_slug: str,
) -> None:
    """Aplica bump determinístico de pacote, valida `just verify` e abre PR."""
    result = run_dependabot_fix_alert(
        repo_dir=repo_dir,
        package=package,
        ecosystem=ecosystem,
        patched_version=patched_version,
        alert_number=alert_number,
        advisory_id=advisory_id,
        alert_url=alert_url,
        manifest_path=manifest_path,
        base_branch=base_branch,
        spec_hub_dir=spec_hub_dir,
        repo_slug=repo_slug,
    )
    click.echo(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    if result.exit_code != 0:
        raise SystemExit(result.exit_code)
