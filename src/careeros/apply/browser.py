"""Fill (and, only when told to, submit) one application in a real browser.

One small adapter per form system. Every adapter fills exactly the approved answers;
if any answer cannot be put in its field, the application is not sent. After the
submit click it waits for the board's own confirmation; a bot check (reCAPTCHA /
hCaptcha challenge) or no confirmation means "handed to you", never a retry trick.
Screenshots before and after are kept as evidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from careeros.apply.answers import Answer
from careeros.core.errors import CareerOSError

CONFIRMED = re.compile(
    r"thank you for (applying|your application|your interest)|application (has been )?"
    r"(submitted|received)|we.ve received your application|successfully submitted",
    re.I,
)


class FillError(CareerOSError):
    pass


@dataclass
class Outcome:
    status: str  # filled | submitted | handed_to_you | failed
    detail: str = ""
    screenshots: list[str] = field(default_factory=list)
    unfilled: list[str] = field(default_factory=list)


def _browser_path(configured: str | None) -> str | None:
    if configured:
        return configured
    found = sorted(Path("/opt/pw-browsers").glob("chromium-*/chrome-linux*/chrome"))
    return str(found[-1]) if found else None


def _text(a: Answer) -> str:
    if isinstance(a.value, bool):
        return "Yes" if a.value else "No"
    if isinstance(a.value, list):
        return ", ".join(map(str, a.value))
    return str(a.value)


# --------------------------------------------------------------------------- adapters


def _failure(a: Answer, exc: Exception) -> str:
    """A required field that can't be filled stops the application; an optional one is
    left blank (it may simply not be shown, e.g. a follow-up question)."""
    return f"{a.label}: {type(exc).__name__}" if a.required else ""


def _gh_combo(page: Any, key: str, option: str) -> None:
    box = page.locator(f'[id="{key}"]')
    box.click()
    box.fill(option[:40])
    opt = page.get_by_role("option", name=option, exact=True)
    if opt.count() == 0:
        opt = page.locator('[role="option"]').filter(has_text=option[:40])
    opt.first.click(timeout=5000)


def _gh_location(page: Any, value: str) -> None:
    """Type the city, then take the suggestion that matches the rest of your city line
    (e.g. "Brampton, Ontario, Canada"), else the first one."""
    city, *rest = [p.strip() for p in value.split(",")]
    box = page.locator('[id="candidate-location"]')
    box.click()
    box.press_sequentially(city, delay=60)
    options = page.locator('[id^="react-select-candidate-location-option"]')
    options.first.wait_for(timeout=10000)
    for part in reversed(rest):
        match = options.filter(has_text=part)
        if match.count():
            match.first.click()
            return
    options.first.click()


def fill_greenhouse(page: Any, answers: list[Answer]) -> list[str]:
    unfilled = []
    for a in answers:
        if a.status != "ok":
            continue
        try:
            if a.kind == "file":
                page.set_input_files(f'input[type=file][id="{a.key}"]', str(a.value))
            elif a.key == "location" and a.section == "location":
                _gh_location(page, _text(a))
            elif a.key == "race" and page.locator('[id="hispanic_ethnicity"]').count():
                # The race question only appears after the Hispanic/Latino question.
                _gh_combo(page, "hispanic_ethnicity", _text(a))
                if page.locator('[id="race"]').count():
                    _gh_combo(page, "race", _text(a))
            elif a.kind in ("select", "boolean"):
                _gh_combo(page, a.key, _text(a))
            elif a.kind == "multiselect":
                for v in a.value if isinstance(a.value, list) else [a.value]:
                    _gh_combo(page, a.key, str(v))
            else:
                page.locator(f'[id="{a.key}"]').fill(_text(a))
        except Exception as exc:
            unfilled.append(_failure(a, exc))
    return [u for u in unfilled if u]


def fill_ashby(page: Any, answers: list[Answer]) -> list[str]:
    unfilled = []
    for a in answers:
        if a.status != "ok":
            continue
        try:
            entry = page.locator(f'[data-field-path="{a.key}"]').first
            if a.kind == "file":
                entry.locator("input[type=file]").set_input_files(str(a.value))
            elif a.kind == "boolean":
                entry.get_by_role("button", name="Yes" if a.value else "No", exact=True).click()
            elif a.kind in ("select", "multiselect"):
                for v in a.value if isinstance(a.value, list) else [a.value]:
                    entry.locator("label").filter(has_text=str(v)).last.click()
            elif a.kind == "location":
                box = entry.locator("input").first
                box.fill(_text(a).split(",")[0])
                page.locator('[role="option"]').first.click(timeout=8000)
            elif a.kind == "textarea":
                entry.locator("textarea").first.fill(_text(a))
            else:
                entry.locator("input").first.fill(_text(a))
        except Exception as exc:
            unfilled.append(_failure(a, exc))
    return [u for u in unfilled if u]


def fill_lever(page: Any, answers: list[Answer]) -> list[str]:
    unfilled = []
    for a in answers:
        if a.status != "ok":
            continue
        sel = f'[name="{a.key}"]'
        try:
            if a.kind == "file":
                page.set_input_files(f"input[type=file]{sel}", str(a.value))
            elif a.kind in ("select", "boolean", "multiselect"):
                values = a.value if isinstance(a.value, list) else [_text(a)]
                tag = page.locator(sel).first.evaluate("e => e.tagName + ':' + (e.type || '')")
                for v in values:
                    if tag.startswith("SELECT"):
                        page.locator(sel).select_option(label=str(v))
                    else:
                        page.locator(f'{sel}[value="{v}"]').check(force=True)
            elif a.kind == "location":
                page.locator(sel).first.fill(_text(a))
                page.locator(".dropdown-location, [role=option]").first.click(timeout=5000)
            else:
                page.locator(sel).first.fill(_text(a))
        except Exception as exc:
            unfilled.append(_failure(a, exc))
    return [u for u in unfilled if u]


FILLERS = {"greenhouse": fill_greenhouse, "ashby": fill_ashby, "lever": fill_lever}
SUBMIT = {
    "greenhouse": "button[type=submit]:has-text('Submit application')",
    "ashby": "button:has-text('Submit Application')",
    "lever": "#btn-submit, button:has-text('Submit application')",
}


def _bot_check(page: Any) -> bool:
    """A visible CAPTCHA challenge (not the invisible badge)."""
    for frame in page.frames:
        url = frame.url or ""
        if ("recaptcha" in url and "bframe" in url) or ("hcaptcha" in url and "challenge" in url):
            try:
                el = frame.frame_element()
                if el.is_visible() and (el.bounding_box() or {}).get("height", 0) > 100:
                    return True
            except Exception:  # noqa: S112 - detached frame: not a visible challenge
                continue
    return False


def run(
    ats: str,
    url: str,
    answers: list[Answer],
    evidence_dir: Path,
    *,
    submit: bool,
    browser_path: str | None = None,
    headless: bool = True,
) -> Outcome:
    """Open the form, fill every approved answer, and (``submit=True``) send it."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise FillError(
            "Playwright is not installed: pip install -e '.[apply]' && playwright install chromium"
        ) from exc
    evidence_dir.mkdir(parents=True, exist_ok=True)
    shots: list[str] = []
    with sync_playwright() as p:
        kwargs: dict[str, Any] = {"headless": headless}
        path = _browser_path(browser_path)
        try:
            browser = p.chromium.launch(**kwargs)
        except Exception:
            if not path:
                raise
            browser = p.chromium.launch(executable_path=path, **kwargs)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 1800})
            page.goto(url, wait_until="networkidle", timeout=60000)
            unfilled = FILLERS[ats](page, answers)
            before = evidence_dir / "filled.png"
            page.screenshot(path=str(before), full_page=True)
            shots.append(str(before))
            if unfilled:
                return Outcome("failed", "could not fill: " + "; ".join(unfilled), shots, unfilled)
            if not submit:
                return Outcome("filled", "filled, not submitted (dry run)", shots)
            page.locator(SUBMIT[ats]).first.click()
            try:
                page.wait_for_function(
                    "re => new RegExp(re, 'i').test(document.body.innerText) "
                    "|| /confirmation|thanks|success/.test(location.href)",
                    arg=CONFIRMED.pattern,
                    timeout=30000,
                )
                confirmed = True
            except Exception:
                confirmed = False
            after = evidence_dir / "after-submit.png"
            page.screenshot(path=str(after), full_page=True)
            shots.append(str(after))
            if confirmed:
                return Outcome("submitted", "the board confirmed the application", shots)
            if _bot_check(page):
                return Outcome("handed_to_you", "a bot check appeared: finish this one yourself",
                               shots)  # fmt: skip
            errors = page.locator("[role=alert], .error, .field-error, [aria-invalid=true]")
            msg = "; ".join(t.strip() for t in errors.all_inner_texts()[:4] if t.strip())
            detail = "no confirmation from the board" + (f": {msg}" if msg else "")
            return Outcome("handed_to_you", detail + "; finish this one yourself", shots)
        finally:
            browser.close()
