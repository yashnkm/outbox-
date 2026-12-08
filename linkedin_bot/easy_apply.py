"""Walks the LinkedIn Easy Apply modal: fills each step, then submits."""
from __future__ import annotations

import logging
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from playwright.sync_api import Locator, Page

from .answers import AnswerBank, clean_question, pick_option
from .browser import check_security, first_visible
from .config import ROOT
from .pacing import pause

log = logging.getLogger(__name__)

MAX_STEPS = 12
MODAL_SELECTORS = [
    "div.jobs-easy-apply-modal",
    "div[data-test-modal][role='dialog']",
    "div.artdeco-modal[role='dialog']",
]
GROUP_SELECTORS = [
    "div[data-test-form-element]",
    "div.jobs-easy-apply-form-section__grouping",
    "div.fb-dash-form-element",
]
TEXT_INPUT_SEL = (
    "textarea, input[type='text'], input[type='tel'], input[type='email'], "
    "input[type='number'], input[type='url'], input:not([type])"
)
PLACEHOLDER_OPTIONS = {"select an option", "select", ""}


@dataclass
class ApplyResult:
    status: str  # applied | dry_run | skipped_unknown | error
    reason: str = ""
    unknown: list[dict] = field(default_factory=list)


class EasyApplier:
    def __init__(self, page: Page, bank: AnswerBank, cfg: dict):
        self.page = page
        self.bank = bank
        a = cfg["apply"]
        self.dry_run = bool(a.get("dry_run"))
        self.on_unknown = a.get("on_unknown_question", "skip")
        self.unfollow = bool(a.get("unfollow_company", True))
        rp = a.get("resume_path")
        self.resume = (ROOT / rp) if rp and (ROOT / rp).exists() else None
        self.delay = cfg["limits"]["delay_between_actions_sec"]

    # ------------------------------------------------------------------ main flow
    def apply(self, apply_button: Locator) -> ApplyResult:
        apply_button.click()
        modal = first_visible(self.page, MODAL_SELECTORS, timeout_ms=10000)
        if modal is None:
            check_security(self.page)
            return ApplyResult("error", "Easy Apply window did not open")

        for _ in range(MAX_STEPS):
            check_security(self.page)
            pause(self.delay)
            self._upload_resume_if_needed(modal)

            unknown = self._fill_step(modal)
            if unknown:
                if not self._handle_unknown(unknown):
                    return ApplyResult("skipped_unknown", "unanswered: " + "; ".join(u["question"] for u in unknown), unknown)

            submit = first_visible(modal, ["button[aria-label='Submit application']"])
            if submit:
                if self.unfollow:
                    self._untick_follow(modal)
                if self.dry_run:
                    self._discard()
                    return ApplyResult("dry_run", "filled every step; did not submit (dry_run)")
                submit.click()
                return self._confirm_submitted()

            nxt = first_visible(modal, [
                "button[aria-label='Review your application']",
                "button[aria-label='Continue to next step']",
                "footer button.artdeco-button--primary",
            ])
            if nxt is None:
                self._discard()
                return ApplyResult("error", "no Next/Review/Submit button found")
            nxt.click()
            time.sleep(1.2)

            errors = self._error_questions(modal)
            if errors:
                if not self._handle_unknown(errors):
                    return ApplyResult("skipped_unknown", "rejected: " + "; ".join(u["question"] for u in errors), errors)
                nxt.click()
                time.sleep(1.2)
                if self._error_questions(modal):
                    self._discard()
                    return ApplyResult("error", "form still has errors after manual fix")

        self._discard()
        return ApplyResult("error", f"more than {MAX_STEPS} steps")

    # ------------------------------------------------------------------ steps
    def _groups(self, modal: Locator) -> list[Locator]:
        for sel in GROUP_SELECTORS:
            loc = modal.locator(sel)
            n = loc.count()
            if n:
                return [loc.nth(i) for i in range(n)]
        return []

    def _fill_step(self, modal: Locator) -> list[dict]:
        unknown = []
        for group in self._groups(modal):
            try:
                if not group.is_visible():
                    continue
                problem = self._fill_group(group)
            except Exception as e:  # one odd field should not crash the run
                log.debug("field error: %s", e)
                problem = {"question": clean_question(group.inner_text()), "options": [], "error": str(e)}
            if problem:
                unknown.append(problem)
        return unknown

    def _question(self, group: Locator) -> str:
        for sel in ("legend", "label", "span.t-bold"):
            loc = group.locator(sel).first
            if loc.count():
                q = clean_question(loc.inner_text())
                if q:
                    return q
        return clean_question(group.inner_text())

    def _fill_group(self, group: Locator) -> dict | None:
        if group.locator("input[type='file']").count():
            return None
        q = self._question(group)

        # Radio buttons
        radios = group.locator("input[type='radio']")
        if radios.count():
            if group.locator("input[type='radio']:checked").count():
                return None
            labels = self._labels_for(group, radios)
            choice = pick_option(self.bank.answer(q), [t for t, _ in labels])
            if choice is None:
                return {"question": q, "options": [t for t, _ in labels]}
            for text, el in labels:
                if text == choice:
                    el.click()
                    return None

        # Dropdown
        select = group.locator("select")
        if select.count():
            s = select.first
            current = s.evaluate("e => e.selectedIndex >= 0 ? e.options[e.selectedIndex].text.trim() : ''")
            if current.lower() not in PLACEHOLDER_OPTIONS:
                return None
            options = [o for o in s.evaluate("e => Array.from(e.options).map(o => o.text.trim())")
                       if o.lower() not in PLACEHOLDER_OPTIONS]
            choice = pick_option(self.bank.answer(q), options)
            if choice is None:
                return {"question": q, "options": options}
            s.select_option(label=choice)
            return None

        # Checkboxes
        boxes = group.locator("input[type='checkbox']")
        if boxes.count():
            if group.locator("input[type='checkbox']:checked").count():
                return None
            labels = self._labels_for(group, boxes)
            ans = self.bank.answer(q)
            if boxes.count() == 1:
                if ans and ans.strip().lower() in ("yes", "true", "agree", "checked"):
                    labels[0][1].click()
                    return None
                if ans and ans.strip().lower() in ("no", "false"):
                    return None
                return {"question": q, "options": [t for t, _ in labels]}
            choice = pick_option(ans, [t for t, _ in labels])
            if choice is None:
                return {"question": q, "options": [t for t, _ in labels]}
            for text, el in labels:
                if text == choice:
                    el.click()
                    return None

        # Text / number / textarea
        inp = group.locator(TEXT_INPUT_SEL)
        if inp.count():
            field_ = inp.first
            if (field_.input_value() or "").strip():
                return None  # LinkedIn pre-filled it
            ident = (field_.get_attribute("id") or "").lower()
            numeric = field_.get_attribute("type") == "number" or "numeric" in ident
            ans = self.bank.answer(q, numeric=numeric)
            if not ans:
                return {"question": q, "options": []}
            field_.fill(str(ans))
            if (field_.get_attribute("role") == "combobox"
                    or field_.get_attribute("aria-autocomplete")):
                opt = first_visible(self.page, ["[role='listbox'] [role='option']",
                                                ".basic-typeahead__selectable"], timeout_ms=3000)
                if opt:
                    opt.click()
            return None

        return None

    @staticmethod
    def _labels_for(group: Locator, inputs: Locator) -> list[tuple[str, Locator]]:
        out = []
        for i in range(inputs.count()):
            inp = inputs.nth(i)
            iid = inp.get_attribute("id")
            lab = group.locator(f"label[for='{iid}']") if iid else group.locator("label").nth(i)
            if lab.count():
                out.append((clean_question(lab.first.inner_text()), lab.first))
            else:
                out.append((inp.get_attribute("value") or "", inp))
        return out

    def _error_questions(self, modal: Locator) -> list[dict]:
        errs = modal.locator(".artdeco-inline-feedback--error")
        out = []
        for i in range(errs.count()):
            e = errs.nth(i)
            if not e.is_visible():
                continue
            group = e.locator("xpath=ancestor::div[@data-test-form-element][1]")
            q = self._question(group) if group.count() else ""
            msg = clean_question(e.inner_text())
            out.append({"question": q or msg, "options": [], "error": msg})
        return out

    def _upload_resume_if_needed(self, modal: Locator) -> None:
        if not self.resume:
            return
        inputs = modal.locator("input[type='file']")
        if inputs.count() == 0:
            return
        selected = modal.locator(
            ".jobs-document-upload-redesign-card__container--selected, "
            ".jobs-resume-picker__resume--selected, "
            "[data-test-document-upload-selected-file]"
        )
        if selected.count():
            return
        for i in range(inputs.count()):
            inp = inputs.nth(i)
            ident = ((inp.get_attribute("id") or "") + (inp.get_attribute("name") or "")).lower()
            if "cover" in ident:
                continue
            log.info("    uploading resume %s", self.resume.name)
            inp.set_input_files(str(self.resume))
            time.sleep(3)
            return

    def _untick_follow(self, modal: Locator) -> None:
        box = modal.locator("input#follow-company-checkbox")
        try:
            if box.count() and box.is_checked():
                modal.locator("label[for='follow-company-checkbox']").first.click()
        except Exception:
            pass

    # ------------------------------------------------------------------ endings
    def _handle_unknown(self, unknown: list[dict]) -> bool:
        """True if the application can continue (a human filled it in)."""
        if self.on_unknown == "pause" and not sys.stdin.isatty():
            log.warning("    on_unknown_question=pause needs a terminal; skipping this job instead")
        elif self.on_unknown == "pause":
            print("\n  The bot has no answer for:")
            for u in unknown:
                print(f"   - {u['question']}" + (f"  options: {u['options']}" if u.get("options") else ""))
            input("  Answer them in the browser window, then press Enter here to continue... ")
            return True
        self._discard()
        return False

    def _confirm_submitted(self) -> ApplyResult:
        done = first_visible(self.page, [
            "text=/application was sent/i",
            "text=/application submitted/i",
            "h3:has-text('Application sent')",
        ], timeout_ms=15000)
        modal_open = first_visible(self.page, ["button[aria-label='Submit application']"])
        for sel in ("button[aria-label='Dismiss']", "button:has-text('Done')"):
            btn = first_visible(self.page, [sel], timeout_ms=2000)
            if btn:
                btn.click()
                break
        if done or not modal_open:
            return ApplyResult("applied")
        return ApplyResult("error", "clicked Submit but saw no confirmation")

    def _discard(self) -> None:
        try:
            dismiss = first_visible(self.page, ["button[aria-label='Dismiss']",
                                                "button[data-test-modal-close-btn]"], timeout_ms=2000)
            if dismiss:
                dismiss.click()
            confirm = first_visible(self.page, [
                "button[data-control-name='discard_application_confirm_btn']",
                "button[data-test-dialog-secondary-btn]",
                "button:has-text('Discard')",
            ], timeout_ms=3000)
            if confirm:
                confirm.click()
            time.sleep(1)
        except Exception as e:
            log.debug("discard failed: %s", e)
