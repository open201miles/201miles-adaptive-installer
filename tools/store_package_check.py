"""Use the signed Store package like a tester: start it, write a note, get an answer from a local model, start it again.

Runs only on a machine that GitHub discards after the job. The package keeps its real identity there.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import time
from pathlib import Path

from tools import msix_lifecycle_check as cycle
from tools import msix_lifecycle_win32 as win
from tools.desktop_backend import _sha256

SCHEMA = "mile201.store-package-check.v1"
# WebView2 reads extra arguments of an elevated app only from this policy, one value per executable.
POLICY = r"SOFTWARE\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments"
DEBUGGER = 9333
PAGES = {"1-agents": "/agenten/running", "2-roles": "/agenten/blueprints", "3-start": "/", "4-tasks": "/tasks",
         "5-notes": "/notizen"}
NOTE = "Büchertausch im Hof"
QUESTION = "Nenne drei Dinge, die man für einen Büchertausch im Hof braucht. Antworte kurz."
# The invented book swap from the Store entry: role names, and tasks with the number of their agent (0 = nobody).
AGENTS = ("Jona", "Mira", "Toni")
TASKS = (("Den Raum für Regen reservieren", "Reserve an indoor space in case of rain", 0),
         ("Leseecke für Kinder vorbereiten", "Set up the reading corner for children", 2),
         ("Schilder für die Büchertische gestalten", "Design signs for the book tables", 0),
         ("Aufbauplan auf Vollständigkeit prüfen", "Check the setup plan", 3),
         ("Einladung zum Büchertausch entwerfen", "Draft the book swap invitation", 1))
CALL = """async ([method, path, body]) => {
  const response = await fetch(path, {method, headers: {'Content-Type': 'application/json'}, body: body && JSON.stringify(body)});
  if (!response.ok) throw new Error(`${method} ${path}: ${response.status}`);
  return response.json();
}"""


@contextlib.contextmanager
def _running(package: cycle.FixturePackage, owned: dict, timeout: int):
    """Start the app as the Start menu does and close it the way a person does."""
    shell = win.OwnedShell(win.activate(f"{owned['family']}!{package.app_id}"), owned["full_name"], package.executable)
    evidence = None
    try:
        evidence = cycle._read_ready(package, owned["family"], shell, timeout)
        yield evidence
    finally:
        try:
            cycle._close(shell, evidence, timeout)
        finally:
            shell.release()


@contextlib.contextmanager
def _window(playwright, evidence: dict, output: Path):
    """The page that the app shows in its own window. Nothing here signs in."""
    origin = f"http://127.0.0.1:{evidence['ports'][0]}"
    browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{DEBUGGER}")
    try:
        deadline = time.monotonic() + 30
        while not (found := [page for context in browser.contexts for page in context.pages
                             if page.url.startswith(origin + "/")]):
            cycle._require(time.monotonic() < deadline, "Das App-Fenster zeigt mile201 nicht an.")
            time.sleep(0.5)
            browser.contexts[0].pages[0].title()  # lets Playwright notice new windows
        page = found[0]
        try:
            yield page, origin
        except Exception:
            page.screenshot(path=output / "failed.png")
            raise
    finally:
        browser.close()  # only disconnects


def _first_use(page, origin: str, model: str, output: Path) -> dict:
    page.wait_for_load_state()
    status = page.evaluate("fetch('/api/gui/capabilities').then(response => response.status)")
    cycle._require(page.url == origin + "/" and status == 200, "Die App öffnet die Startseite nicht angemeldet.")
    seen = {"opened": "/", "signed_in": True, "language": page.evaluate("document.documentElement.lang")}
    page.screenshot(path=output / "first-start.png")
    page.evaluate("localStorage.setItem('bach-lang', 'de')")  # the language of the Store entry
    page.set_viewport_size({"width": 1920, "height": 1080})

    page.goto(origin + "/notizen")
    page.locator("#note-title-input").fill(NOTE)
    page.locator("#note-body-input").fill("Tische, Kisten, Schilder")
    page.locator('#note-create-form [type="submit"]').click()
    page.locator("#notes-list-container", has_text=NOTE).wait_for()
    seen["note_without_model"] = True

    page.goto(origin + "/chat")
    chat = page.locator("[data-mile201-chat]")
    chat.locator("[data-choose-model]").wait_for()
    page.screenshot(path=output / "chat-without-model.png")
    chat.locator("[data-choose-model]").click()
    choice = page.locator("[data-chat-model]")
    choice.locator("[data-models]").select_option(model)
    choice.locator("[data-save]").click()
    choice.locator("[data-clear]").wait_for()  # offered only for a saved choice
    page.screenshot(path=output / "model.png")

    page.goto(origin + "/chat")
    chat.locator("[data-ready-state]").wait_for()
    chat.locator("[data-input]").fill(QUESTION)
    started = time.monotonic()
    chat.locator("[data-send]").click()
    answer = chat.locator('[data-log] [data-role="assistant"] [data-message]')
    answer.wait_for(timeout=300_000)
    seen.update(model=model, question=QUESTION, answer=answer.inner_text().strip(),
                seconds_to_answer=round(time.monotonic() - started, 1))
    cycle._require(bool(seen["answer"]), "Das Modell hat nicht geantwortet.")
    page.screenshot(path=output / "chat.png")
    return seen


def _book_swap(page, model: str) -> list[dict]:
    """Three agents and five tasks. No agent runs: the tasks only show who is meant to do them."""
    numbers = [0]
    for name in AGENTS:
        role = page.evaluate(CALL, ["POST", "/api/agent-studio/blueprints", {
            "name": name.lower(), "title": name, "kind": "role", "persona_role": "expert_role",
            "persona_prompt": "Antworte kurz.", "expected_version": 0}])
        version = page.evaluate(CALL, ["GET", "/api/system/core-agents", None])["configuration_version"]
        page.evaluate(CALL, ["POST", f"/api/agent-studio/blueprints/{role['id']}/materialize", {
            "expected_version": role["version"], "configuration_version": version,
            "execution": {"backend": "ollama", "model": model, "mode": "safe"}}])
        numbers.append(role["id"])
    agents = page.evaluate(CALL, ["GET", "/api/system/core-agents", None])["agents"]
    cycle._require([agent["status"] for agent in agents] == ["ready"] * len(AGENTS), "Die Agenten sind nicht startbereit.")
    return [page.evaluate(CALL, ["POST", "/api/tasks", {
        "title": title, **({"assignee": f"system-blueprint-{numbers[agent]}", "assignee_kind": "agent"} if agent else {}),
        **({"status": "in_progress", "priority": "high"} if agent == 1 else {})}])["task"] for title, _, agent in TASKS]


def _pictures(page, origin: str, output: Path, pages: dict, suffix: str = "") -> None:
    for name, path in pages.items():
        page.goto(origin + path)
        page.wait_for_timeout(4000)  # the pages load their content after they open
        page.screenshot(path=output / f"page-{name}{suffix}.png")


def _second_use(page, origin: str, model: str, output: Path) -> dict:
    page.set_viewport_size({"width": 1920, "height": 1080})
    page.wait_for_load_state()
    tasks = _book_swap(page, model)
    _pictures(page, origin, output, PAGES)
    cycle._require(NOTE in page.locator("#notes-list-container").inner_text(), "Die Notiz fehlt nach dem Neustart.")
    page.goto(origin + "/chat")
    page.locator("[data-mile201-chat] [data-ready-state]").wait_for()  # the chosen model is still set
    page.locator("[data-sessions] button").first.wait_for(state="attached")
    for task, (_, title, _) in zip(tasks, TASKS):
        page.evaluate(CALL, ["PATCH", f"/api/tasks/{task['id']}", {"title": title, "expected_version": task["version"]}])
    page.evaluate("localStorage.setItem('bach-lang', 'en')")
    _pictures(page, origin, output, {"4-tasks": PAGES["4-tasks"]}, "-en")
    return {"note_kept": True, "model_kept": True, "conversation_kept": True}


def check(path: Path, *, model: str, output: Path, timeout: int, report: dict) -> None:
    import winreg

    from playwright.sync_api import sync_playwright

    package = cycle._inspect(path, _sha256(path))
    report["package"] = {"name": package.name, **package.summary()}
    cycle._require(not win.registrations(package.name), "Das Paket ist auf diesem Rechner schon installiert.")
    with winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, POLICY) as key:
        winreg.SetValueEx(key, package.executable, 0, winreg.REG_SZ,
                          f"--remote-debugging-address=127.0.0.1 --remote-debugging-port={DEBUGGER}")
    win.add(path)
    owned = cycle._registration(package)
    with sync_playwright() as playwright:
        for name, use in (("first_start", lambda *window: _first_use(*window, model, output)),
                          ("second_start", lambda *window: _second_use(*window, model, output))):
            with _running(package, owned, timeout) as evidence, _window(playwright, evidence, output) as window:
                report[name] = {"seconds_to_ready": evidence["seconds"], **use(*window)}
    win.remove(owned["full_name"])
    cycle._require(not win.registrations(package.name), "Die Deinstallation ist nicht bestätigt.")
    report["removed"] = True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Benutzt das signierte Store-Paket auf einem Wegwerfrechner von GitHub.")
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--model", required=True, help="Ein Modell, das Ollama auf diesem Rechner schon geladen hat")
    parser.add_argument("--output", type=Path, required=True, help="Vorhandener Ordner für die Bildschirmfotos")
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args(argv)
    if (os.environ.get("GITHUB_ACTIONS"), os.environ.get("RUNNER_ENVIRONMENT")) != ("true", "github-hosted"):
        parser.error("Diese Prüfung installiert die App und läuft nur auf einem Wegwerfrechner von GitHub.")
    report = {"schema": SCHEMA, "status": "failed"}
    try:
        check(args.package.resolve(), model=args.model, output=args.output.resolve(), timeout=args.timeout, report=report)
        report["status"] = "passed"
    except Exception as error:  # Whatever went wrong belongs in the protocol.
        report["error"] = f"{type(error).__name__}: {error}"
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
