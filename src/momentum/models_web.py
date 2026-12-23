"""The page Modelle: every model with all its rules, switching, changing, copying, importing."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NamedTuple

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from . import profiles, store

IMPORT_BODY = 64 * 1024
BACKTEST = {"zeitraum": "Zeitraum", "wert_nach_aufloesung_eur": "Wert nach Verkauf und Steuer (€)",
            "rendite_pa_netto": "Rendite p. a. netto", "max_verlust": "Größter Verlust",
            "schlechtestes_jahr": "Schlechtestes Jahr", "orders_pro_jahr": "Orders je Jahr"}
SHARES = {"rendite_pa_netto", "max_verlust", "schlechtestes_jahr"}


def _number(text: str) -> float | str:
    try:
        return float(text.strip().replace(",", "."))
    except ValueError:
        return text  # normalize() names the field that is wrong


def from_form(form: dict[str, str], old: dict[str, Any]) -> dict[str, Any]:
    """The edited model: the form's values over the stored one. Changed rules void the old backtest figures."""
    flat: dict[str, Any] = {"label": form.get("label", ""), "modell_id": old.get("modell_id", "")}
    for field in profiles.FIELDS:
        if field.kind == "bool":
            flat[field.path] = form.get(field.path) == "ja"
        else:
            value = _number(form.get(field.path, ""))
            flat[field.path] = value / 100 if field.kind == "pct" and isinstance(value, float) else value
    model = profiles.normalize(profiles._nest(flat))
    if profiles.params(model) == profiles.params(old) and "backtest" in old:
        model["backtest"] = old["backtest"]
    return model


def _shown(value: Any, kind: str) -> str:
    if kind == "bool":
        return "ja" if value else "nein"
    text = f"{value * 100 if kind == 'pct' else value:g}".replace(".", ",")
    return f"{text} %" if kind == "pct" else text


def view() -> dict[str, Any]:
    models, builtin = profiles.every(), profiles.builtin()
    own = store.load_models().get("own") or {}
    rows = [(f.label, [_shown(profiles.params(m)[f.key], f.kind) for m in models.values()]) for f in profiles.FIELDS]
    tests = []
    for name, label in BACKTEST.items():
        values = []
        for model in models.values():
            value = (model.get("backtest") or {}).get(name)
            if value is None:
                values.append("–")
            elif name in SHARES:
                values.append(f"{value * 100:.1f} %".replace(".", ","))
            else:
                values.append(f"{value:,.0f}".replace(",", ".") if isinstance(value, float) else str(value))
        tests.append((label, values))
    forms = {}
    for key, model in models.items():
        params = profiles.params(model)
        forms[key] = [(f.path, f.label, f.kind, params[f.key] * 100 if f.kind == "pct" else params[f.key])
                      for f in profiles.FIELDS]
    return {"models": models, "rows": rows, "tests": tests, "forms": forms, "active": profiles.active_key(),
            "builtin": set(builtin), "changed": set(own)}


class Web(NamedTuple):
    """What the page needs from the app."""

    current: Callable[..., Any]
    writing: Callable[..., Any]
    page: Callable[..., Any]
    back: Callable[[str], Response]
    busy: Callable[[], bool]
    changed: Callable[[bool], None]  # drops the plan made with the old rules; True: another model


def _activate(web: Web, session: Any, form: dict[str, str]) -> None:
    key = form.get("key", "")
    if key in profiles.every() and key != profiles.active_key():
        profiles.activate(key)
        web.changed(True)
        store.log("Modell", "gewechselt", key)
        session.say("Modell gewechselt. Bitte den Plan neu berechnen - er ist ein volles Rebalancing.")


def _save(web: Web, session: Any, form: dict[str, str]) -> None:
    key, models = form.get("key", ""), profiles.every()
    if key not in models:
        return
    try:
        model = from_form(form, models[key])
    except ValueError as error:
        session.say(str(error), True)
        return
    profiles.save({key: model})
    if key == profiles.active_key():
        web.changed(False)
    store.log("Modell", "geändert", f"{key}: {profiles.params(model)}")
    session.say(f"„{model['label']}“ gespeichert.")


def _copy(web: Web, session: Any, form: dict[str, str]) -> None:
    models, label = profiles.every(), form.get("label", "").strip()
    if form.get("key", "") not in models:
        return
    if profiles.slug(label) in models:
        session.say("Diesen Namen gibt es schon.", True)
        return
    try:
        profiles.save({profiles.slug(label): profiles.normalize(models[form["key"]] | {"label": label})})
        session.say(f"„{label}“ angelegt. Ändern, dann aktivieren.")
    except ValueError as error:
        session.say(str(error), True)


def _delete(web: Web, session: Any, form: dict[str, str]) -> None:
    key = form.get("key", "")
    active = key == profiles.active_key()
    if active and key not in profiles.builtin():
        session.say("Das aktive Modell kann nicht gelöscht werden - erst ein anderes aktivieren.", True)
        return
    profiles.delete(key)
    if active:
        web.changed(False)
    store.log("Modell", "gelöscht oder zurückgesetzt", key)
    session.say("Erledigt.")


def _import(web: Web, session: Any, form: dict[str, str]) -> None:
    try:
        found = profiles.parse(form.get("json", ""))
    except ValueError as error:
        session.say(str(error), True)
        return
    active = profiles.active_key()
    profiles.save(found)
    if active in found:
        web.changed(False)
    store.log("Modell", "importiert", ", ".join(found))
    session.say(f"Importiert: {', '.join(m['label'] for m in found.values())}.")


ACTIONS = {"aktivieren": _activate, "speichern": _save, "kopieren": _copy, "loeschen": _delete, "import": _import}


def register(app: FastAPI, web: Web) -> None:
    @app.get("/modelle", response_class=HTMLResponse)
    def models_page(request: Request) -> Any:
        return web.page(request, web.current(request), "models.html", title="Modelle", **view())

    @app.post("/modelle/{action}")
    async def change(request: Request, action: str) -> Response:
        limit = [IMPORT_BODY] if action == "import" else []
        session, form = await web.writing(request, *limit)
        if action not in ACTIONS:
            raise HTTPException(404)
        if web.busy():
            session.say("Erst die laufende Berechnung abwarten.", True)
        else:
            ACTIONS[action](web, session, form)
        return web.back("/plan" if form.get("back") == "plan" else "/modelle")
