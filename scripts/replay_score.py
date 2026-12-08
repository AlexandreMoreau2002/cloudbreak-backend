"""
Banc de recette du score (story 11.5) : rejoue des relevés Open-Meteo enregistrés, heure par
heure, et compare V0 (avant l'Epic 11), V1 (formule courante) et un repère simple « couche en
vallée et sommet dégagé » (voir scripts/replay/reference.py). Aucun appel réseau.

    cd backend && source .venv/bin/activate
    export PYTHONPATH=.:scripts

    # 1. une ligne par heure rejouée (V0, V1, repère), tableau, JSON ou CSV
    python scripts/replay_score.py rows [--fixtures FICHIER|DOSSIER ...] [--hours 6 9 12]
        [--model best_match|all] [--alert-min high] [--format table|json|csv] [--output FICHIER]

    # 2. métriques sur les cas observés étiquetés (mers ratées, fausses alertes, incertains,
    #    effectifs par bassin et par horizon)
    python scripts/replay_score.py cases [--cases scripts/replay/cases.json] [--fixtures ...]

    # 3. best_match contre un autre modèle (décision D6), variantes stricte et tolérante
    python scripts/replay_score.py models --fixtures tests/fixtures/replay

Relevés : `tests/fixtures/open_meteo_*.json` (Moucherotte) et `tests/fixtures/replay/capture_*.json`
(produits par scripts/capture_open_meteo.py, un appel réseau par relevé).
"""

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from replay.cases import load_cases
from replay.engine import (
    DEFAULT_HOURS,
    DEFAULT_MODEL,
    ROOT,
    Fixture,
    ReplayRow,
    expand_fixture_paths,
    load_fixture,
    missing_pressure_levels,
    replay_fixture,
)
from replay.metrics import DEFAULT_ALERT_MIN, VERDICT_RANK, resolve_cases
from replay.models import comparison_table, compare_pair, pair_fixtures
from replay.report import (
    alert_summary,
    metrics_report,
    rows_csv,
    rows_json,
    rows_table,
)

DEFAULT_FIXTURE_DIRS = [ROOT / "tests" / "fixtures", ROOT / "tests" / "fixtures" / "replay"]
DEFAULT_CASES = ROOT / "scripts" / "replay" / "cases.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("rows", "cases", "models"):
        command = sub.add_parser(name)
        command.add_argument("--fixtures", nargs="+", type=Path, default=DEFAULT_FIXTURE_DIRS)
        command.add_argument("--hours", nargs="+", type=int, default=list(DEFAULT_HOURS))
        command.add_argument("--alert-min", choices=list(VERDICT_RANK), default=DEFAULT_ALERT_MIN)
        command.add_argument("--format", choices=["table", "json", "csv"], default="table")
        command.add_argument("--output", type=Path, help="fichier de sortie (défaut : écran)")
        command.add_argument("--model", default=DEFAULT_MODEL, help="modèle des relevés, ou all")
        if name == "cases":
            command.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    return parser


def load_fixtures(paths: list[Path], model: str) -> list[Fixture]:
    existing = [path for path in paths if path.exists()]
    fixtures = [load_fixture(path) for path in expand_fixture_paths(existing)]
    return [f for f in fixtures if model == "all" or f.model == model]


async def replay_all(fixtures: list[Fixture], hours: list[int]) -> list[ReplayRow]:
    rows: list[ReplayRow] = []
    for fixture in fixtures:
        rows.extend(await replay_fixture(fixture, hours))
    return rows


def emit(text: str, output: Path | None) -> None:
    if output is None:
        sys.stdout.write(text + "\n")
    else:
        output.write_text(text + "\n", encoding="utf-8")


async def run(args: argparse.Namespace) -> str:
    if args.command == "models":
        return await run_models(args)
    fixtures = load_fixtures(args.fixtures, args.model)
    if not fixtures:
        raise SystemExit("aucun relevé trouvé (voir --fixtures et --model)")
    rows = await replay_all(fixtures, args.hours)

    if args.command == "rows":
        if args.format == "json":
            return rows_json(rows)
        if args.format == "csv":
            return rows_csv(rows)
        return f"{rows_table(rows)}\n\n{alert_summary(rows, args.alert_min)}"

    resolved = resolve_cases(load_cases(args.cases), rows)
    text, structured = metrics_report(resolved, args.alert_min)
    return json.dumps(structured, indent=1, ensure_ascii=False) if args.format == "json" else text


async def run_models(args: argparse.Namespace) -> str:
    fixtures = load_fixtures(args.fixtures, "all")
    pairs = pair_fixtures(fixtures)
    if not pairs:
        raise SystemExit("aucun couple best_match / autre modèle sur les mêmes jours")
    blocks: list[str] = []
    structured = []
    for baseline, other in pairs:
        missing = missing_pressure_levels(other)
        _, _, summaries = await compare_pair(baseline, other, args.hours, args.alert_min, missing)
        header = f"{baseline.name} {baseline.dates[0]} -> {baseline.dates[-1]} : {other.model}"
        blocks.append(
            f"{header}\nniveaux de pression absents de {other.model} : {missing or 'aucun'}\n"
            f"{comparison_table(summaries, args.alert_min)}"
        )
        structured.append({"peak": baseline.name, "model": other.model, "missing_levels": missing})
    return "\n\n".join(blocks)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    app_logger = logging.getLogger("app")
    previous_level = app_logger.level
    app_logger.setLevel(logging.ERROR)  # cellules indisponibles : attendu ici
    try:
        emit(asyncio.run(run(args)), args.output)
    finally:
        app_logger.setLevel(previous_level)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.ERROR)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    raise SystemExit(main())
