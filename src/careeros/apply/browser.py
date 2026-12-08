"""Browser driver for application forms (Playwright, optional dependency).

It reads a form's fields generically (labels, required flags, options), fills values that
``apply.fields`` resolved, clicks the form's own submit button, and reports what the page
showed afterwards. It never solves, hides from, or works around a CAPTCHA: if a challenge
appears, a visible browser waits for the user to solve it; a headless one stops.

Install with ``pip install 'careeros[apply]'`` and ``playwright install chromium``.
"""

from __future__ import annotations

import contextlib
import importlib
import re
import time
from pathlib import Path
from typing import Any, Protocol

from careeros.apply.fields import (
    AUTOCOMPLETE,
    Fill,
    FormField,
    choose_option,
    suggestion_for,
)
from careeros.core.errors import CareerOSError


class BrowserUnavailableError(CareerOSError):
    pass


class FormDriver(Protocol):
    def open(self, url: str) -> None: ...
    def fields(self) -> list[FormField]: ...
    def fill(self, f: FormField, fill: Fill) -> bool: ...
    def submit(self) -> bool: ...
    def challenge_visible(self) -> bool: ...
    def confirmation(self) -> str | None: ...
    def errors(self) -> list[str]: ...
    def screenshot(self, path: Path) -> None: ...
    def render_pdf(self, html: str, path: Path) -> None: ...
    def wait_for_user(self, seconds: float) -> str | None: ...
    def close(self) -> None: ...


CONFIRMATION = re.compile(
    r"(?i)thank(s| you) for (applying|your (application|interest))|application (has been )?"
    r"(submitted|received)|we('ve| have) received your application|successfully (submitted|"
    r"applied)|your application (is|was) (on its way|submitted|sent)"
)

# Reads every visible field, tags it with data-careeros-key, groups radios/checkboxes,
# and finds each field's question text from the nearest container that has some.
_EXTRACT_JS = r"""
() => {
  const shown = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return s.display !== 'none' && s.visibility !== 'hidden' && (r.width > 0 || r.height > 0); };
  // Styled checkboxes/radios and file inputs are often hidden behind a visible control.
  const vis = e => shown(e) || (['file', 'checkbox', 'radio'].includes(e.type)
    && e.parentElement && shown(e.parentElement.closest('div, fieldset, label') || e));
  const yesNo = e => { let n = e.parentElement;
    for (let i = 0; n && i < 5; i++, n = n.parentElement) {
      const b = [...n.querySelectorAll('button')]
        .filter(x => /^(yes|no)$/i.test(clean(x.innerText)));
      if (b.length === 2) return b;
      if (b.length > 2) return null; }
    return null; };
  const flagged = e => { const box = e.closest('[class*="field" i], fieldset, li');
    return !!(box && box.querySelector(
      'label[class*="required" i], [class*="required" i] > label'));
  };
  const clean = t => (t || '').replace(/\s+/g, ' ').trim();
  const labelOf = e => {
    if (e.id) { const l = document.querySelector(`label[for="${CSS.escape(e.id)}"]`);
      if (l && clean(l.innerText)) return clean(l.innerText); }
    const l = e.closest('label'); if (l && clean(l.innerText)) return clean(l.innerText);
    return clean(e.getAttribute('aria-label') || '');
  };
  const question = (el, exclude) => {
    let n = el.parentElement;
    for (let i = 0; n && i < 7; i++, n = n.parentElement) {
      const lines = (n.innerText || '').split('\n').map(clean)
        .filter(t => t && !exclude.has(t) && !/^[*✱]$/.test(t));
      if (lines.length) {
        let q = lines[0];
        if (lines.length > 1 && /^[*✱]$/.test(clean(lines[1]))) q += '*';
        return q;
      }
    }
    return '';
  };
  const out = []; let k = 0; const groups = {};
  const els = document.querySelectorAll('input, textarea, select');
  for (const e of els) {
    const t = (e.type || '').toLowerCase();
    if (['hidden','submit','button','search','image','reset'].includes(t)) continue;
    if (e.name === 'g-recaptcha-response' || e.name === 'h-captcha-response') continue;
    if (e.closest('[aria-hidden="true"]') && t !== 'file') continue;
    if (!vis(e)) continue;
    const req = !!(e.required || e.getAttribute('aria-required') === 'true');
    if (t === 'radio' || t === 'checkbox') {
      const gname = e.name || ('anon' + k);
      if (!groups[gname]) { groups[gname] = {inputs: [], req: false}; }
      groups[gname].inputs.push(e); groups[gname].req = groups[gname].req || req;
      continue;
    }
    const key = 'f' + (k++); e.setAttribute('data-careeros-key', key);
    let kind = e.tagName === 'TEXTAREA' ? 'textarea' : e.tagName === 'SELECT' ? 'select' : t;
    if (e.getAttribute('role') === 'combobox' || e.getAttribute('aria-autocomplete') === 'list')
      kind = 'combobox';
    if (!['text','email','tel','textarea','file','select','combobox','date','url','number']
        .includes(kind)) kind = 'text';
    if (kind === 'url' || kind === 'number') kind = 'text';
    const all = e.tagName === 'SELECT' ? [...e.options].map(o => clean(o.text)) : [];
    const opts = all.filter(o => o && !/^(select|choose|please select|--|month|year|day)/i
      .test(o));
    let label = labelOf(e);
    if (!label || /^(attach|upload|select\.\.\.)/i.test(label) || kind === 'select') {
      // Exclude every select's option texts so a neighbour's placeholder is not the label.
      const ex = new Set(all);
      document.querySelectorAll('select option').forEach(o => ex.add(clean(o.text)));
      label = question(e, ex) || label;
    }
    const required = req || flagged(e) || /[*✱]\s*$/.test(label);
    out.push({key, label, kind, required, options: opts, name: e.name || e.id || '',
              multiple: false});
  }
  for (const [gname, g] of Object.entries(groups)) {
    const key = 'f' + (k++);
    const options = g.inputs.map(i => labelOf(i) || clean(i.value));
    g.inputs.forEach((i, idx) => { i.setAttribute('data-careeros-key', key);
      i.setAttribute('data-careeros-opt', String(idx)); });
    const single = g.inputs.length === 1 && g.inputs[0].type === 'checkbox';
    let label = single ? (labelOf(g.inputs[0]) || question(g.inputs[0], new Set())) :
      question(g.inputs[0], new Set(options));
    let kind = g.inputs[0].type; let opts = single ? [] : options;
    // Yes/No rendered as buttons next to a hidden checkbox (seen on Ashby boards).
    const btns = single ? yesNo(g.inputs[0]) : null;
    if (btns) { kind = 'radio'; opts = ['Yes', 'No'];
      btns.forEach(b => b.setAttribute('data-careeros-btn', key));
      label = question(g.inputs[0], new Set(['Yes', 'No'])) || label; }
    const required = g.req || flagged(g.inputs[0]) || /[*✱]\s*$/.test(label);
    out.push({key, label, kind, required, options: opts, name: gname,
              multiple: kind === 'checkbox' && !single});
  }
  return out;
}
"""

# Options of the list a combobox controls (aria-controls/aria-owns), visible ones only.
_OPTIONS_JS = r"""
(key) => {
  const el = document.querySelector(`[data-careeros-key="${key}"]`);
  const id = el && (el.getAttribute('aria-controls') || el.getAttribute('aria-owns'));
  const root = (id && document.getElementById(id)) || document;
  return [...root.querySelectorAll('[role=option]')].filter(o => o.offsetParent !== null)
    .map(o => (o.innerText || '').replace(/\s+/g, ' ').trim());
}
"""
_CLICK_OPTION_JS = r"""
([key, idx]) => {
  const el = document.querySelector(`[data-careeros-key="${key}"]`);
  const id = el && (el.getAttribute('aria-controls') || el.getAttribute('aria-owns'));
  const root = (id && document.getElementById(id)) || document;
  const opts = [...root.querySelectorAll('[role=option]')].filter(o => o.offsetParent !== null);
  if (!opts[idx]) return false;
  opts[idx].scrollIntoView(); opts[idx].click(); return true;
}
"""

_CHALLENGE_JS = r"""
() => [...document.querySelectorAll('iframe')].some(f => {
  const s = (f.src || '') + ' ' + (f.title || '');
  if (!/captcha/i.test(s) || !/challenge|bframe/i.test(s)) return false;
  const r = f.getBoundingClientRect(); const st = getComputedStyle(f);
  return r.height > 100 && r.width > 100 && st.visibility !== 'hidden' && st.opacity !== '0';
})
"""

_ERRORS_JS = r"""
() => [...document.querySelectorAll(
    '[role=alert], .error, [class*="error" i], [aria-invalid=true]')]
  .filter(e => e.offsetParent !== null).map(e => (e.innerText || e.getAttribute('name') || '')
  .replace(/\s+/g, ' ').trim()).filter(t => t && t.length < 200).slice(0, 10)
"""


def _sync_playwright() -> Any:
    try:
        return importlib.import_module("playwright.sync_api").sync_playwright
    except ImportError as exc:
        raise BrowserUnavailableError(
            "The browser add-on is not installed. Run: pip install 'careeros[apply]' and "
            "then: playwright install chromium"
        ) from exc


class PlaywrightDriver:
    """A real browser. ``profile_dir`` keeps cookies between runs (your own browser profile
    for CareerOS, inside the data directory)."""

    def __init__(
        self,
        *,
        headless: bool,
        profile_dir: Path | None = None,
        executable: str | None = None,
        allow_upload: bool = True,
    ) -> None:
        self._pw = _sync_playwright()().start()
        kwargs: dict[str, Any] = {"headless": headless}
        if executable:
            kwargs["executable_path"] = executable
        if profile_dir is not None:
            profile_dir.mkdir(parents=True, exist_ok=True)
            self._ctx = self._pw.chromium.launch_persistent_context(str(profile_dir), **kwargs)
            self._browser = None
        else:
            self._browser = self._pw.chromium.launch(**kwargs)
            self._ctx = self._browser.new_context()
        self.page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        self.allow_upload = allow_upload
        self._fields: dict[str, FormField] = {}

    # ------------------------------------------------------------------ reading
    def open(self, url: str) -> None:
        self.page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        # Busy pages never go idle; the form is there either way.
        with contextlib.suppress(Exception):
            self.page.wait_for_load_state("networkidle", timeout=15_000)
        # Some boards show the form only after an "Apply" button.
        if not self.page.locator("input[type=file], input[type=email]").count():
            btn = self.page.get_by_role("button", name=re.compile(r"^apply", re.I))
            link = self.page.get_by_role("link", name=re.compile(r"^apply", re.I))
            for cand in (btn, link):
                if cand.count():
                    cand.first.click()
                    self.page.wait_for_timeout(2000)
                    break

    def fields(self) -> list[FormField]:
        raw = self.page.evaluate(_EXTRACT_JS)
        out = [FormField(**r) for r in raw]
        for f in out:
            if f.kind == "combobox" and not f.options and not AUTOCOMPLETE.search(f.label):
                f.options = self._combobox_options(f)
        self._fields = {f.key: f for f in out}
        return out

    def _sel(self, f: FormField) -> str:
        return f'[data-careeros-key="{f.key}"]'

    def _open_options(self, f: FormField) -> list[str]:
        """Texts of the visible options of this field's open list."""
        return list(self.page.evaluate(_OPTIONS_JS, f.key))

    def _combobox_options(self, f: FormField) -> list[str]:
        loc = self.page.locator(self._sel(f)).first
        try:
            loc.click(timeout=3000)
            self.page.wait_for_timeout(400)
            opts = self._open_options(f)
            self.page.keyboard.press("Escape")
        except Exception:
            return []
        return [o.strip() for o in opts if o.strip()][:500]

    # ------------------------------------------------------------------ writing
    def fill(self, f: FormField, fill: Fill) -> bool:
        sel = self._sel(f)
        v = fill.value
        try:
            if f.kind == "file":
                if not self.allow_upload:
                    return False
                self.page.locator(sel).first.set_input_files(str(v))
            elif f.kind == "select":
                self.page.locator(sel).first.select_option(label=str(v))
            elif f.kind == "combobox":
                loc = self.page.locator(sel).first
                loc.click()
                loc.fill(str(v))
                self.page.wait_for_timeout(1200)
                shown = self._open_options(f)
                pick = choose_option(str(v), shown) or suggestion_for(str(v), shown)
                if pick is None or not self.page.evaluate(
                    _CLICK_OPTION_JS, [f.key, shown.index(pick)]
                ):
                    # Never accept an unrelated suggestion: clear it and ask the user.
                    loc.fill("")
                    self.page.keyboard.press("Escape")
                    return False
            elif f.kind in ("radio", "checkbox"):
                return self._choose(f, v)
            else:
                self.page.locator(sel).first.fill(str(v))
        except Exception:
            return False
        return True

    def _choose(self, f: FormField, v: Any) -> bool:
        btns = self.page.locator(f'[data-careeros-btn="{f.key}"]')
        if btns.count():
            btns.filter(has_text=re.compile(rf"^{re.escape(str(v))}$", re.I)).first.click()
            return True
        inputs = self.page.locator(self._sel(f))
        if not f.options:  # single checkbox
            box = inputs.first
            want = str(v).lower() == "yes"
            if box.is_checked() != want:
                box.check(force=True) if want else box.uncheck(force=True)
            return True
        wanted = v if isinstance(v, list) else [v]
        for i, opt in enumerate(f.options):
            if opt in wanted:
                inputs.nth(i).check(force=True)
        return True

    def submit(self) -> bool:
        for pat in (r"submit application", r"^submit", r"send application", r"^apply$"):
            btn = self.page.get_by_role("button", name=re.compile(pat, re.I))
            if btn.count():
                btn.last.click()
                return True
        inp = self.page.locator("input[type=submit]")
        if inp.count():
            inp.last.click()
            return True
        return False

    # ------------------------------------------------------------------ observing
    def challenge_visible(self) -> bool:
        return bool(self.page.evaluate(_CHALLENGE_JS))

    def confirmation(self) -> str | None:
        url = self.page.url
        if re.search(r"(?i)/(thanks|thank-you|confirmation|submitted)\b", url):
            return f"confirmation page: {url}"
        try:
            text = self.page.inner_text("body", timeout=3000)
        except Exception:
            return None
        m = CONFIRMATION.search(text)
        return m.group(0) if m else None

    def errors(self) -> list[str]:
        return list(self.page.evaluate(_ERRORS_JS))

    def screenshot(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(path), full_page=True)

    def render_pdf(self, html: str, path: Path) -> None:
        tmp = self._ctx.new_page()
        try:
            tmp.set_content(html)
            tmp.pdf(path=str(path), format="Letter", print_background=True)
        except Exception:
            # Headed Chromium cannot print to PDF; use a short-lived headless browser.
            hb = self._pw.chromium.launch(headless=True)
            try:
                p = hb.new_page()
                p.set_content(html)
                p.pdf(path=str(path), format="Letter", print_background=True)
            finally:
                hb.close()
        finally:
            tmp.close()

    def wait_for_user(self, seconds: float) -> str | None:
        """Wait (visible browser) for the user to finish - solve a challenge or submit.
        Returns confirmation evidence, or None on timeout / window closed."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                got = self.confirmation()
            except Exception:
                return None
            if got:
                return got
            self.page.wait_for_timeout(1500)
        return None

    def close(self) -> None:
        try:
            self._ctx.close()
            if self._browser is not None:
                self._browser.close()
        finally:
            self._pw.stop()
