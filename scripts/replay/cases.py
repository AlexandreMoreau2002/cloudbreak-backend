"""
Cas observés du banc de recette (story 11.5) : format, chargement et validation.

Un cas = un sommet, une date, une heure, la source de l'observation (webcam datée, terrain) et
l'étiquette posée PAR UN HUMAIN en regardant l'image, sans connaître le score. Les étiquettes
vides (null) sont ignorées par les métriques.

Étiquettes :
  sea_visible_from_summit : le sommet est au-dessus d'une mer de nuages visible
  summit_in_cloud         : le sommet est dans le nuage (ou sous une couche)
  clear                   : ciel dégagé, pas de couche en vallée
  uncertain               : image ou observation non concluante (comptée, jamais jugée)

Un cas dont la date ou l'heure est null est un gabarit « à compléter » : il est listé mais ne
produit aucune métrique.
"""

import json
from pathlib import Path
from dataclasses import dataclass
from datetime import date as date_type

SEA = "sea_visible_from_summit"
IN_CLOUD = "summit_in_cloud"
CLEAR = "clear"
UNCERTAIN = "uncertain"
LABELS = (SEA, IN_CLOUD, CLEAR, UNCERTAIN)
SOURCE_TYPES = ("webcam", "terrain", "other")
FORMAT_VERSION = 1


@dataclass(frozen=True)
class Case:
    id: str
    name: str
    lat: float
    lng: float
    altitude: int
    date: str | None
    hour: int | None
    basin: str
    source_type: str
    source_reference: str
    label: str | None
    horizon_days: int | None

    @property
    def complete(self) -> bool:
        """Vrai si la date et l'heure sont renseignées (sinon : gabarit à compléter)."""
        return self.date is not None and self.hour is not None

    @property
    def labeled(self) -> bool:
        return self.label is not None


def _require(condition: bool, case_id: str, message: str) -> None:
    if not condition:
        raise ValueError(f"cas {case_id!r} : {message}")


def parse_case(raw: dict[str, object]) -> Case:
    """Valide un cas brut du fichier JSON et le convertit ; ValueError au premier défaut."""
    case_id = str(raw.get("id", "")).strip()
    if not case_id:
        raise ValueError("cas sans id")
    summit = raw.get("summit")
    _require(isinstance(summit, dict), case_id, "bloc summit manquant")
    assert isinstance(summit, dict)
    for key in ("name", "lat", "lng", "altitude"):
        _require(summit.get(key) is not None, case_id, f"summit.{key} manquant")

    date = raw.get("date")
    if date is not None:
        _require(isinstance(date, str), case_id, "date doit être une chaîne ISO ou null")
        try:
            date_type.fromisoformat(str(date))
        except ValueError:
            raise ValueError(f"cas {case_id!r} : date invalide {date!r}") from None
    hour = raw.get("hour")
    if hour is not None:
        _require(
            isinstance(hour, int) and not isinstance(hour, bool) and 0 <= hour <= 23,
            case_id,
            "hour doit être un entier de 0 à 23 ou null",
        )

    source = raw.get("source") or {}
    _require(isinstance(source, dict), case_id, "source doit être un objet")
    assert isinstance(source, dict)
    source_type = str(source.get("type", "other"))
    _require(source_type in SOURCE_TYPES, case_id, f"source.type inconnu {source_type!r}")

    label = raw.get("label")
    if label == "":
        label = None
    _require(label is None or label in LABELS, case_id, f"étiquette inconnue {label!r}")

    horizon = raw.get("horizon_days")
    _require(
        horizon is None or (isinstance(horizon, int) and not isinstance(horizon, bool)),
        case_id,
        "horizon_days doit être un entier ou null",
    )

    return Case(
        id=case_id,
        name=str(summit["name"]),
        lat=float(summit["lat"]),  # type: ignore[arg-type]
        lng=float(summit["lng"]),  # type: ignore[arg-type]
        altitude=int(summit["altitude"]),  # type: ignore[call-overload]
        date=None if date is None else str(date),
        hour=None if hour is None else int(hour),  # type: ignore[call-overload]
        basin=str(raw.get("basin") or "non renseigné"),
        source_type=source_type,
        source_reference=str(source.get("reference") or ""),
        label=None if label is None else str(label),
        horizon_days=None if horizon is None else int(horizon),  # type: ignore[call-overload]
    )


def load_cases(path: Path) -> list[Case]:
    """Charge et valide un fichier de cas ; ids uniques, version connue."""
    document = json.loads(path.read_text(encoding="utf-8"))
    if document.get("version") != FORMAT_VERSION:
        raise ValueError(f"version de format {document.get('version')!r} non gérée")
    cases = [parse_case(raw) for raw in document.get("cases", [])]
    ids = [case.id for case in cases]
    duplicates = sorted({case_id for case_id in ids if ids.count(case_id) > 1})
    if duplicates:
        raise ValueError(f"ids de cas en double : {', '.join(duplicates)}")
    return cases
