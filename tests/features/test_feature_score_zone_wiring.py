"""
Garde-fou story 11.4 : aucun chemin de production ne score le profil du sommet seul.

Le score lit la couche basse en vallée : tout appelant doit passer par la zone
(`get_forecast_area` / `get_week_forecast_area`), jamais par `get_forecast` / `get_week_forecast`
(profil du sommet seul), qui ne servent plus qu'aux tests du fournisseur.
"""

import ast
from pathlib import Path

APP = Path(__file__).parents[2] / "app"
SUMMIT_ONLY_METHODS = {"get_forecast", "get_week_forecast"}
# Définitions et implémentation du fournisseur : seuls endroits où ces noms existent.
ALLOWED = {
    APP / "domain" / "weather_types.py",
    APP / "services" / "weather.py",
    APP / "services" / "weather_providers" / "open_meteo.py",
}


def _summit_only_calls(path: Path) -> list[int]:
    tree = ast.parse(path.read_text())
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in SUMMIT_ONLY_METHODS
    ]


def test_aucun_appelant_de_production_ne_lit_le_sommet_seul() -> None:
    offenders = {
        str(path.relative_to(APP)): lines
        for path in APP.rglob("*.py")
        if path not in ALLOWED and (lines := _summit_only_calls(path))
    }

    assert offenders == {}


def test_les_trois_appelants_du_score_passent_par_la_zone() -> None:
    expected = {
        APP / "api" / "v1" / "endpoints" / "score.py": {
            "get_forecast_area",
            "get_week_forecast_area",
        },
        APP / "services" / "favorite_alerts.py": {"get_forecast_area"},
    }
    for path, methods in expected.items():
        called = {
            node.func.attr
            for node in ast.walk(ast.parse(path.read_text()))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        assert methods <= called, path
