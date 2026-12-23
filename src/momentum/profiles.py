"""The strategy models: the built-in ones (profiles.json), own and changed ones (stored), the active one.

A model keeps the JSON shape of profiles.json, so that a file with new models can be imported as it is. Every rule
the engine knows is one row in FIELDS; anything else in a model is refused, never silently ignored."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, NamedTuple

from . import store

BUILTIN = Path(__file__).with_name("profiles.json")


class Field(NamedTuple):
    path: str
    key: str  # in the parameters the engine reads
    label: str
    kind: str  # int, pct (a share, typed as percent), eur, bool
    default: Any
    lowest: float = 0
    highest: float = 1


FIELDS = [
    Field("signal.lookback_monate", "lookback_months", "Momentum: Kursgewinn über Monate", "int", 8, 1, 24),
    Field("signal.letzten_monat_auslassen", "skip_last_month", "Den letzten Monat dabei auslassen", "bool", False),
    Field("auswahl.top_n", "top_n", "Anzahl Aktien", "int", 20, 1, 50),
    Field("auswahl.max_je_branche", "max_per_sector", "Höchstens je Branche (0 = beliebig)", "int", 0, 0, 50),
    Field("auswahl.verkaufen_ab_rang", "sell_rank", "Verkaufen erst ab Rang schlechter als (0 = Anzahl Aktien)",
          "int", 0, 0, 200),
    Field("gewichtung.max_gewicht", "max_weight", "Höchstes Zielgewicht je Aktie (%)", "pct", 0.13, 0.01, 1),
    Field("rebalancing.alle_monate", "rebalance_months", "Rebalancing alle Monate", "int", 1, 1, 12),
    Field("rebalancing.gehaltene_werte_unveraendert", "hold_unchanged",
          "Gehaltene Aktien der Auswahl nicht nachkaufen oder teilverkaufen", "bool", True),
    Field("rebalancing.toleranzband", "band", "Sonst: Toleranzband ums Zielgewicht (%)", "pct", 0.0, 0, 1),
    Field("kauf.restgeld.aktiv", "fill", "Restgeld je eine Aktie an die größte Lücke", "bool", True),
    Field("kauf.restgeld.max_gewicht", "fill_max", "Restgeld: höchstens bis Gewicht (%)", "pct", 0.13, 0.01, 1),
    Field("kappung.aktiv", "trim", "Kappung beim Rebalancing", "bool", False),
    Field("kappung.ausloeser_gewicht", "trim_trigger", "Kappen ab Gewicht (%)", "pct", 0.2, 0.01, 1),
    Field("kappung.zielgewicht", "trim_target", "Kappen zurück auf (%)", "pct", 0.13, 0.01, 1),
    Field("trailing_stop.aktiv", "trailing", "Trailing-Stop (täglich geprüft, Verkauf nach Freigabe)", "bool", False),
    Field("trailing_stop.abstand", "trail_distance", "Abstand zum Hoch seit Kauf (%)", "pct", 0.25, 0.01, 0.9),
    Field("nachkauf_monatsende.aktiv", "month_end_buy", "Nachkauf am Monatsende (nur kaufen)", "bool", False),
    Field("nachkauf_monatsende.min_bargeld_anteil", "min_cash_share", "Nachkauf erst ab Bargeldanteil (%)", "pct",
          0.05, 0, 1),
    Field("trendfilter.aktiv", "trend_filter", "Keine Käufe, wenn der S&P 500 unter dem 200-Tage-Schnitt liegt",
          "bool", False),
    Field("gebuehr_je_order_eur", "order_fee_eur", "Gebühr je Order (€)", "eur", 1.0, 0, 100),
    Field("min_order_eur", "min_trade_eur", "Kleinste Order (€)", "eur", 0.0, 0, 100_000),
]
# Rules the engine has exactly one way of doing. Another value means the model needs a newer app.
ONLY = {
    "signal.typ": "kursgewinn",
    "gewichtung.methode": "staerke",
    "auswahl.branchenfeld": "GICS Sector",
    "auswahl.nur_indexmitglieder_am_stichtag": True,
    "rebalancing.stichtag": "letzter_handelstag_im_monat",
    "rebalancing.verkaufen_wenn": "nicht_mehr_in_top_n",
    "kauf.reihenfolge": "staerkste_zuerst",
    "kauf.stueckzahl": "abrunden(zielbetrag/kurs)",
    "kauf.ueberspringen_wenn_kurs_ueber_zielbetrag": True,
    "kauf.restgeld.methode": "je_eine_aktie_an_groesste_luecke",
    "kappung.wann": "rebalancing",
    "trailing_stop.referenz": "hoch_seit_kauf",
    "trailing_stop.pruefung": "taeglich_schlusskurs",
    "trailing_stop.ausfuehrung": "naechster_handelstag_eroeffnung",
    "trailing_stop.keine_stop_order_beim_broker": True,
    "trailing_stop.kein_oco": True,
    "nachkauf_monatsende.nur_kaufen": True,
}
TEXTS = ("label", "modell_id")
DROPPED = ("start_kapital_eur",)  # in older files and saved models; the capital is the account's cash now


def _flat(value: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, item in value.items():
        if isinstance(item, dict) and prefix + key != "backtest":
            out |= _flat(item, f"{prefix}{key}.")
        else:
            out[prefix + key] = item
    return out


def _nest(flat: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for path, value in flat.items():
        *parents, name = path.split(".")
        node = out
        for parent in parents:
            node = node.setdefault(parent, {})
        node[name] = value
    return out


def _value(field: Field, raw: Any) -> Any:
    number = isinstance(raw, int | float) and not isinstance(raw, bool) and math.isfinite(raw)
    if field.kind == "bool" and isinstance(raw, bool):
        return raw
    if (field.kind != "bool" and number and field.lowest <= raw <= field.highest
            and (field.kind != "int" or raw == int(raw))):
        return int(raw) if raw == int(raw) and field.kind != "pct" else float(raw)
    scale = 100 if field.kind == "pct" else 1
    wanted = "ja oder nein" if field.kind == "bool" else f"{field.lowest * scale:g} bis {field.highest * scale:g}"
    raise ValueError(f"{field.label}: erlaubt ist {wanted}.")


def normalize(model: Any) -> dict[str, Any]:
    """The model with every value checked and filled in, or ValueError."""
    if not isinstance(model, dict):
        raise ValueError("Ein Modell ist ein JSON-Objekt.")
    flat = _flat(model)
    label = str(flat.get("label") or "").strip()
    if not 1 <= len(label) <= 40:
        raise ValueError("Jedes Modell braucht einen Namen (label) mit höchstens 40 Zeichen.")
    known = {f.path for f in FIELDS} | set(ONLY) | {*TEXTS, *DROPPED, "backtest"}
    if unknown := sorted(set(flat) - known):
        raise ValueError(f"{label}: diese Angaben kennt die App nicht: {', '.join(unknown)[:300]}")
    for path, value in ONLY.items():
        if path in flat and flat[path] != value:
            raise ValueError(f"{label}: {path} kann nur „{value}“ sein.")
    out = {path: flat.get(path, value) for path, value in ONLY.items() if path in flat or path.endswith((".typ",))}
    out |= {f.path: _value(f, flat.get(f.path, f.default)) for f in FIELDS}
    if out["auswahl.verkaufen_ab_rang"] and out["auswahl.verkaufen_ab_rang"] < out["auswahl.top_n"]:
        raise ValueError(f"{label}: der Verkaufsrang darf nicht kleiner als die Anzahl Aktien sein.")
    if out["kappung.zielgewicht"] > out["kappung.ausloeser_gewicht"]:
        raise ValueError(f"{label}: das Kappungsziel darf nicht über dem Auslöser liegen.")
    out |= {"label": label, "modell_id": str(flat.get("modell_id") or "")[:40]}
    if isinstance(flat.get("backtest"), dict):
        out["backtest"] = {str(k)[:40]: v for k, v in flat["backtest"].items()
                           if isinstance(v, int | float | str) and len(str(v)) <= 40}
    return _nest(out)


def parse(text: str) -> dict[str, dict[str, Any]]:
    """{key: model} from a file like profiles.json or from one single model."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError) as error:
        raise ValueError("Das ist kein gültiges JSON.") from error
    if not isinstance(data, dict):
        raise ValueError("Erwartet wird ein JSON-Objekt.")
    common = data.get("gemeinsam") or {}
    safety = common.get("sicherheit") or {} if isinstance(common, dict) else {}
    if any(value is not True for value in safety.values()):
        raise ValueError("Die Sicherheitsregeln (Freigabe, Vorschau, nur eigene Positionen) gelten immer.")
    found = data["profile"] if isinstance(data.get("profile"), dict) else {slug(str(data.get("label") or "")): data}
    if not found or len(found) > 20:
        raise ValueError("Erwartet werden 1 bis 20 Modelle.")
    fee = common.get("gebuehr_je_order_eur") if isinstance(common, dict) else None
    return {slug(key): normalize(({"gebuehr_je_order_eur": fee} if fee is not None else {}) | model
                                 if isinstance(model, dict) else model)
            for key, model in found.items()}


def slug(text: str) -> str:
    plain = text.lower().translate({ord("ä"): "ae", ord("ö"): "oe", ord("ü"): "ue", ord("ß"): "ss"})
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:30] or "modell"


def builtin() -> dict[str, dict[str, Any]]:
    return parse(BUILTIN.read_text(encoding="utf-8"))


def every() -> dict[str, dict[str, Any]]:
    return builtin() | (store.load_models().get("own") or {})


def active_key() -> str:
    key = str(store.load_models().get("active") or "normal")
    return key if key in every() else "normal"


def params(model: dict[str, Any]) -> dict[str, Any]:
    flat = _flat(model)
    return {f.key: flat.get(f.path, f.default) for f in FIELDS}


def save(found: dict[str, dict[str, Any]]) -> None:
    with store.locked("models"):
        data = store.load_models()
        data["own"] = (data.get("own") or {}) | found
        store.save_models(data)


def activate(key: str) -> None:
    with store.locked("models"):
        store.save_models(store.load_models() | {"active": key})


def delete(key: str) -> None:
    """An own model goes away; a changed built-in one is as delivered again."""
    with store.locked("models"):
        data = store.load_models()
        (data.get("own") or {}).pop(key, None)
        store.save_models(data)
