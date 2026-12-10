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
    # 4. vérité terrain (story 12.0) : V0, V1 et repère contre METAR, stations et webcams,
    #    par horizon (historique, J+0, J+1, J+2), par bassin et par jeu ; mers ratées et porte
    python scripts/replay_score.py truth [--datasets reglage validation direct] [--hours 9 12 15]
        [--start AAAA-MM-JJ] [--end AAAA-MM-JJ] [--format table|json]
    python scripts/replay_score.py truth --datasets test --final --version v1-2026-12

    # 5. calibrage de la vérité automatique contre les étiquettes webcam
    python scripts/replay_score.py truth-check

    # 6. J0 observé (story 12.5) : observation lue 2 h et 3 h avant le créneau, seule ou avec
    #    V1, et persistance de la veille ; J0 seulement (voir scripts/replay/observed.py)
    python scripts/replay_score.py truth-obs [--datasets reglage validation] [--lags 2 3]

Relevés : `tests/fixtures/open_meteo_*.json` (Moucherotte) et `tests/fixtures/replay/capture_*.json`
(produits par scripts/capture_open_meteo.py, un appel réseau par relevé).
"""

import sys
import json
import asyncio
import logging
import argparse
from typing import Any
from pathlib import Path
from datetime import datetime
from dataclasses import asdict, replace

from app.domain.model_consensus import RULES

from replay.cases import LABELS, load_cases
from replay.consensus import combine, sunshine_by_hour, surface_rows_all
from replay.truth_sources import load_webcam_labels
from replay.truth_metrics import join, truth_report
from replay.models import comparison_table, compare_pair, pair_fixtures
from replay.observed import DEFAULT_LAGS, observe_basin, observed_report
from replay.metrics import DEFAULT_ALERT_MIN, VERDICT_RANK, resolve_cases
from replay.basins import DEFAULT_BASINS, TRUTH_DIR, load_basin_observations, load_basins
from replay.datasets import (
    DATASETS,
    TEST,
    TUNING,
    LockedTestSetError,
    dataset_of,
    days_of,
    guard_test_set,
    record_test_usage,
)
from replay.truth import (
    DOUBT,
    NO_SEA,
    PARIS,
    SEA,
    Calibration,
    CalibrationInput,
    build_slots,
    calibrate,
    confusion,
    evaluate,
    observe,
    station_index,
)
from replay.engine import (
    DEFAULT_HOURS,
    DEFAULT_MODEL,
    ROOT,
    Fixture,
    ReplayRow,
    dedupe_rows,
    expand_fixture_paths,
    find_peak,
    load_fixture,
    load_peaks,
    missing_pressure_levels,
    replay_fixture,
)
from replay.report import (
    alert_summary,
    metrics_report,
    rows_csv,
    rows_json,
    rows_table,
    text_table,
)

DEFAULT_FIXTURE_DIRS = [ROOT / "tests" / "fixtures", ROOT / "tests" / "fixtures" / "replay"]
DEFAULT_CASES = ROOT / "scripts" / "replay" / "cases.json"
DEFAULT_BENCH = ROOT / "data" / "bench"
DEFAULT_TRUTH_FIXTURES = [DEFAULT_BENCH / "captures", DEFAULT_BENCH / "forecast"]
SUIVI = ROOT.parent / "docs" / "fiabilite-meteo" / "suivi"
DEFAULT_WEBCAM = SUIVI / "cas.csv"
DEFAULT_USAGE_LOG = SUIVI / "usage-jeu-test.csv"
TRUTH_HOURS = [9, 12, 15]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("rows", "cases", "models"):
        command = sub.add_parser(name)
        command.add_argument("--fixtures", nargs="+", type=Path, default=DEFAULT_FIXTURE_DIRS)
        command.add_argument("--hours", nargs="+", type=int, default=list(DEFAULT_HOURS))
        command.add_argument("--alert-min", choices=list(VERDICT_RANK), default=DEFAULT_ALERT_MIN)
        formats = ["table", "json", "csv"] if name == "rows" else ["table", "json"]
        command.add_argument("--format", choices=formats, default="table")
        command.add_argument("--output", type=Path, help="fichier de sortie (défaut : écran)")
        command.add_argument("--model", default=DEFAULT_MODEL, help="modèle des relevés, ou all")
        if name == "cases":
            command.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    for name in ("truth", "truth-check", "truth-obs"):
        command = sub.add_parser(name)
        command.add_argument("--basins", type=Path, default=DEFAULT_BASINS)
        command.add_argument("--truth-dir", type=Path, default=TRUTH_DIR)
        command.add_argument("--webcam", type=Path, default=DEFAULT_WEBCAM)
        command.add_argument("--format", choices=["table", "json"], default="table")
        command.add_argument("--output", type=Path, help="fichier de sortie (défaut : écran)")
        if name == "truth-check":
            continue
        command.add_argument("--datasets", nargs="+", choices=list(DATASETS), default=[TUNING])
        command.add_argument("--start", help="premier jour (AAAA-MM-JJ)")
        command.add_argument("--end", help="dernier jour (AAAA-MM-JJ)")
        command.add_argument("--hours", nargs="+", type=int, default=TRUTH_HOURS)
        command.add_argument("--final", action="store_true", help="ouvre le jeu de test")
        command.add_argument("--version", help="version jugée (obligatoire avec le jeu de test)")
        command.add_argument("--usage-log", type=Path, default=DEFAULT_USAGE_LOG)
        command.add_argument("--fixtures", nargs="+", type=Path, default=DEFAULT_TRUTH_FIXTURES)
        command.add_argument("--model", default=DEFAULT_MODEL)
        command.add_argument("--consensus", choices=list(RULES), default=None)
        command.add_argument("--second-model", default="meteoswiss_icon_ch2")
        command.add_argument("--alert-min", choices=list(VERDICT_RANK), default=DEFAULT_ALERT_MIN)
        if name == "truth-obs":
            command.add_argument("--lags", nargs="+", type=int, default=list(DEFAULT_LAGS))
    return parser


def load_fixtures(paths: list[Path], model: str) -> list[Fixture]:
    """Relevés existants, sans doublon de fichier, captures (`capture_*`) en premier.

    Les captures couvrent des plages entières depuis une même source : quand un relevé
    d'incident d'un jour recouvre une capture, c'est la capture qui fait foi (dedupe_rows).
    """
    existing = [path for path in paths if path.exists()]
    unique = list(dict.fromkeys(p.resolve() for p in expand_fixture_paths(existing)))
    unique.sort(key=lambda path: not path.name.startswith("capture_"))
    fixtures = [load_fixture(path) for path in unique]
    return [f for f in fixtures if model == "all" or f.model == model]


async def replay_all(fixtures: list[Fixture], hours: list[int]) -> list[ReplayRow]:
    rows: list[ReplayRow] = []
    for fixture in fixtures:
        rows.extend(await replay_fixture(fixture, hours))
    return dedupe_rows(rows)


def emit(text: str, output: Path | None) -> None:
    if output is None:
        sys.stdout.write(text + "\n")
    else:
        output.write_text(text + "\n", encoding="utf-8")


async def run(args: argparse.Namespace) -> str:
    if args.command == "truth":
        return await run_truth(args)
    if args.command == "truth-check":
        return run_truth_check(args)
    if args.command == "truth-obs":
        return await run_truth_obs(args)
    if args.command == "models":
        return await run_models(args)
    fixtures = load_fixtures(args.fixtures, args.model)
    if not fixtures:
        raise SystemExit("aucun relevé trouvé (voir --fixtures et --model)")
    cases = load_cases(args.cases) if args.command == "cases" else []
    # un cas étiqueté à une heure hors --hours doit tout de même être rejoué
    hours = sorted(set(args.hours) | {case.hour for case in cases if case.complete})
    rows = await replay_all(fixtures, hours)

    if args.command == "rows":
        if args.format == "json":
            return rows_json(rows)
        if args.format == "csv":
            return rows_csv(rows)
        return f"{rows_table(rows)}\n\n{alert_summary(rows, args.alert_min)}"

    resolved = resolve_cases(cases, rows)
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
        structured.append(
            {
                "peak": baseline.name,
                "dates": [baseline.dates[0], baseline.dates[-1]],
                "model": other.model,
                "missing_levels": missing,
                "variants": [asdict(summary) for summary in summaries],
            }
        )
    if args.format == "json":
        return json.dumps(structured, indent=1, ensure_ascii=False)
    return "\n\n".join(blocks)


def _today() -> str:
    return datetime.now(PARIS).date().isoformat()


def _summit(peaks: list[dict[str, Any]], slug: str) -> dict[str, Any]:
    peak = find_peak(peaks, slug=slug)
    if peak is None:
        raise SystemExit(f"sommet inconnu dans les bassins : {slug}")
    return peak


async def run_truth(args: argparse.Namespace) -> str:
    """V0, V1 et repère contre la vérité terrain, sur les jours des jeux demandés."""
    try:
        guard_test_set(args.datasets, args.final, args.version)
    except LockedTestSetError as error:
        raise SystemExit(str(error)) from error
    today = _today()
    days = days_of(args.datasets, today, args.start, args.end)
    if not days:
        raise SystemExit("aucun jour à évaluer (voir --datasets, --start et --end)")
    thresholds, basins = load_basins(args.basins)
    webcam = load_webcam_labels(args.webcam)
    peaks = load_peaks()
    slots = []
    coords: dict[str, tuple[float, float]] = {}
    for basin in basins:
        peak = _summit(peaks, basin.peak)
        coords[basin.id] = (float(peak["lat"]), float(peak["lng"]))
        reports, hours = load_basin_observations(basin, args.truth_dir)
        slots += build_slots(
            basin.id, int(peak["altitude"]), days, args.hours, reports, hours, thresholds, webcam
        )
    wanted = set(days)
    fixtures = [
        replace(fixture, dates=[day for day in fixture.dates if day in wanted])
        for fixture in load_fixtures(args.fixtures, args.model)
    ]
    rows = await replay_all([fixture for fixture in fixtures if fixture.dates], args.hours)
    consensus_info: dict[str, object] | None = None
    if args.consensus is not None:
        second_fixtures = load_fixtures(args.fixtures, args.second_model)
        second_fixtures = [
            replace(fixture, dates=[day for day in fixture.dates if day in wanted])
            for fixture in second_fixtures
        ]
        second_fixtures = [fixture for fixture in second_fixtures if fixture.dates]
        second_rows = surface_rows_all(second_fixtures, args.hours)
        sunshine: dict[
            tuple[float, float, str, int, int | None], tuple[float | None, float | None]
        ] = {}
        for fixture in second_fixtures:
            for (date, hour, horizon), values in sunshine_by_hour(fixture).items():
                if date in fixture.dates:
                    sunshine[
                        (round(fixture.lat, 3), round(fixture.lng, 3), date, hour, horizon)
                    ] = values
        rows, fallback_hours = combine(
            rows, second_rows, sunshine, args.consensus, second_model=args.second_model
        )
        consensus_info = {
            "rule": args.consensus,
            "model": args.model,
            "second_model": args.second_model,
            "fallback_hours": fallback_hours,
        }
    try:
        judged = join(slots, rows, coords)
    except ValueError as error:
        raise SystemExit(str(error)) from error
    text, structured = truth_report(judged, args.alert_min)
    if consensus_info is not None:
        structured["consensus"] = consensus_info
    if TEST in args.datasets:
        # le journal ne garde que les chiffres du jeu de test, jamais mêlés aux autres jeux
        summary = " ; ".join(
            f"{name} {data['detected']}/{data['sea']} détectées, "
            f"{data['correct_alerts']}/{data['alerts']} annonces justes"
            for name, data in structured["by_dataset"].items()
            if name.startswith(f"{TEST} ")
        )
        record_test_usage(args.usage_log, args.version, "truth test", summary, today)
    if args.format == "json":
        return json.dumps(structured, indent=1, ensure_ascii=False)
    if consensus_info is None:
        return text
    return (
        f"consensus {args.consensus} : {args.model} + {args.second_model} ; "
        f"heures en repli sur le principal : {consensus_info['fallback_hours']}\n\n{text}"
    )


async def run_truth_obs(args: argparse.Namespace) -> str:
    """J0 observé (story 12.5) : V1, observation antérieure et veille, contre la vérité."""
    if TEST in args.datasets:
        raise SystemExit("truth-obs ne lit jamais le jeu de test (réservé à la recette 12.7)")
    days = days_of(args.datasets, _today(), args.start, args.end)
    if not days:
        raise SystemExit("aucun jour à évaluer (voir --datasets, --start et --end)")
    thresholds, basins = load_basins(args.basins)
    webcam = load_webcam_labels(args.webcam)
    peaks = load_peaks()
    slots, observed = [], {}
    coords: dict[str, tuple[float, float]] = {}
    for basin in basins:
        peak = _summit(peaks, basin.peak)
        altitude = int(peak["altitude"])
        coords[basin.id] = (float(peak["lat"]), float(peak["lng"]))
        reports, hours = load_basin_observations(basin, args.truth_dir)
        slots += build_slots(
            basin.id, altitude, days, args.hours, reports, hours, thresholds, webcam
        )
        try:
            observed |= observe_basin(
                basin.id, altitude, days, args.hours, reports, hours, thresholds, args.lags
            )
        except ValueError as error:
            raise SystemExit(str(error)) from error
    wanted = set(days)
    fixtures = [
        replace(fixture, dates=[day for day in fixture.dates if day in wanted])
        for fixture in load_fixtures(args.fixtures, args.model)
    ]
    rows = await replay_all([fixture for fixture in fixtures if fixture.dates], args.hours)
    try:
        judged = join(slots, rows, coords)
    except ValueError as error:
        raise SystemExit(str(error)) from error
    text, structured = observed_report(judged, observed, args.lags, args.alert_min)
    if args.format == "json":
        return json.dumps(structured, indent=1, ensure_ascii=False)
    return text


def _describe(result: Calibration) -> str:
    thresholds = result.thresholds
    verdict = "accepté" if result.accepted else "refusé"
    return (
        f"sec <= {thresholds.dry_rh:.0f} %, nuage >= {thresholds.cloud_rh:.0f} % : accord "
        f"{result.agree}/{result.judged}, couverture {result.judged}/{result.total} -> {verdict}"
    )


def _calibration_dict(result: Calibration) -> dict[str, Any]:
    return {
        **asdict(result),
        "agreement": result.agreement,
        "coverage": result.coverage,
        "accepted": result.accepted,
    }


def run_truth_check(args: argparse.Namespace) -> str:
    """Accord de la règle automatique avec les étiquettes webcam (jeu de test exclu)."""
    thresholds, basins = load_basins(args.basins)
    labels = {
        key: label
        for key, label in load_webcam_labels(args.webcam).items()
        if dataset_of(key[1]) != TEST  # le jeu de test ne sert jamais au réglage
    }
    peaks = load_peaks()
    inputs = []
    for basin in basins:
        own = sorted(
            (day, hour, label)
            for (basin_id, day, hour), label in labels.items()
            if basin_id == basin.id
        )
        if not own:
            continue
        altitude = int(_summit(peaks, basin.peak)["altitude"])
        reports, hours = load_basin_observations(basin, args.truth_dir)
        stations = station_index(hours)
        for day, hour, label in own:
            report, station = observe(reports, stations, day, hour, thresholds.max_age_min)
            inputs.append(CalibrationInput(report, station, altitude, label))
    if not inputs:
        raise SystemExit("aucune étiquette webcam exploitable (voir --webcam)")
    matrix = confusion(inputs, thresholds)
    current = evaluate(inputs, thresholds)
    best = calibrate(inputs, thresholds)
    body = [[label, *(matrix[(label, auto)] for auto in (SEA, NO_SEA, DOUBT))] for label in LABELS]
    if args.format == "json":
        structured = {
            "labels": len(inputs),
            "confusion": [
                {"webcam": webcam, "auto": auto, "count": count}
                for (webcam, auto), count in sorted(matrix.items())
            ],
            "current": _calibration_dict(current),
            "best": _calibration_dict(best),
        }
        return json.dumps(structured, indent=1, ensure_ascii=False)
    return "\n\n".join(
        [
            f"Calibrage de la vérité automatique : {len(inputs)} étiquettes webcam",
            "Lignes : webcam ; colonnes : règle automatique\n"
            + text_table(["webcam", SEA, NO_SEA, DOUBT], body),
            f"Seuils actuels : {_describe(current)}",
            f"Meilleurs seuils : {_describe(best)}",
            "Règle d'acceptation : accord >= 90 % et couverture >= 50 % (spec Epic 12, §3).",
        ]
    )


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
    logging.basicConfig(level=logging.ERROR)  # PYTHONPATH=.:scripts requis (voir plus haut)
    raise SystemExit(main())
