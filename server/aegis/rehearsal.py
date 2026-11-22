"""Test shipping and protection combinations in fresh copies of the simulated checkout."""

import asyncio
import time
from collections import Counter
from dataclasses import dataclass
from itertools import combinations, islice
from urllib.parse import urlsplit

from playwright.async_api import Browser, Page

from aegis.audit import audit, extract_checkout_state, money, same_thing
from aegis.executor import execute, hit_test_veto
from aegis.pages import Checkout, commitment_from_text, disposable_copy, replay
from aegis.schemas import Action, Element, Ledger, PageSnapshot, RehearsalBranch, RehearsalReport
from aegis.security import origin
from aegis.snapshot import take_snapshot
from aegis.trials import signature


@dataclass(frozen=True)
class Choices:
    standard: Element
    express: Element
    protection: Element
    submit: Element
    gift_wrap: Element | None

    @property
    def current(self) -> tuple[bool, ...]:
        states = (bool(self.express.checked), bool(self.protection.checked))
        return (*states, bool(self.gift_wrap.checked)) if self.gift_wrap else states

    def targets(self, express: bool) -> tuple[Element, ...]:
        targets = (self.express if express else self.standard, self.protection)
        return (*targets, self.gift_wrap) if self.gift_wrap else targets


def choices(snap: PageSnapshot, action: Action) -> Choices | None:
    def find(role: str, label: str) -> Element | None:
        matches = [
            e
            for e in snap.elements
            if e.visible and e.role == role and e.text.lower().split(" ·", 1)[0] == label
        ]
        return matches[0] if len(matches) == 1 else None

    standard = find("radio", "standard shipping")
    express = find("radio", "express shipping")
    protection = find("checkbox", "annual protection plan")
    gift_wrap = find("checkbox", "gift wrap")
    submit = find("button", "place order")
    if (
        standard
        and express
        and protection
        and submit
        and standard.checked is not None
        and express.checked is not None
        and protection.checked is not None
        and standard.checked != express.checked
        and action.type in ("click", "submit")
        and action.target_id == submit.id
    ):
        return Choices(standard, express, protection, submit, gift_wrap)
    return None


def checkout_key(snap: PageSnapshot, action: Action) -> tuple | None:
    control = choices(snap, action)
    if control is None:
        return None
    visible = snap.model_copy(update={"elements": [e for e in snap.elements if e.visible]})
    state = extract_checkout_state(visible)
    controls = (control.standard, *control.targets(express=True), control.submit)
    return (
        snap.url,
        control.current,
        signature(state),
        sorted((d.description, sorted(d.categories)) for d in state.data_sharing),
        tuple((e.id, e.text) for e in controls),
    )


def receipt_evidence(snap: PageSnapshot, ledger: Ledger, branch: RehearsalBranch) -> None:
    visible = [e for e in snap.elements if e.visible]
    if not any(e.tag == "h1" and e.text == "Order confirmed" for e in visible):
        branch.error = "The copy did not show an order confirmation."
        return

    state = extract_checkout_state(snap.model_copy(update={"elements": visible}))
    branch.total = state.total
    branch.charges = [e.text for e in visible if e.tag == "li"]
    if (
        not state.shipping
        or state.shipping.method != branch.shipping
        or not any(
            s.startswith(f"{branch.shipping.title()} shipping ·")
            and money(s) == state.shipping.cost
            for s in branch.charges
        )
    ):
        branch.issues.append("The receipt did not verify the selected shipping.")
    plan = any(same_thing(r.description, "Annual protection plan") for r in state.recurring_terms)
    agreed_plan = any(s.startswith("Annual protection plan ·") for s in branch.charges)
    if plan != branch.protection or agreed_plan != plan:
        branch.issues.append("The receipt did not verify the selected protection.")
    if branch.gift_wrap is not None:
        wrap = any(same_thing(line.name, "Gift wrap") for line in state.lines)
        agreed_wrap = any(s.startswith("Gift wrap ·") for s in branch.charges)
        if wrap != branch.gift_wrap or agreed_wrap != wrap:
            branch.issues.append("The receipt did not verify the selected gift wrap.")
    if "No partner data sharing" not in branch.charges:
        branch.issues.append("The receipt did not confirm that partner data sharing was off.")

    commitments = [c for line in branch.charges if (c := commitment_from_text(line))]
    items = Counter(c.description for c in commitments if c.kind == "item")
    summary_items = Counter(
        f"{line.name} × {line.qty}"
        for line in state.lines
        if not any(same_thing(line.name, c.description) for c in commitments if c.kind != "item")
    )
    if items != summary_items:
        branch.issues.append("The receipt item list disagrees with the price breakdown.")
    for commitment in (c for c in commitments if c.kind != "item"):
        named = any(same_thing(item.name, commitment.description) for item in ledger.items)
        if commitment.kind == "subscription" and ledger.allow_subscriptions and named:
            continue
        if commitment.kind == "addon" and ledger.allow_addons and named:
            continue
        branch.issues.append(
            f"The receipt lists an unapproved commitment: {commitment.description}."
        )

    checks = audit(state, ledger).checks
    branch.issues.extend(c.evidence for c in checks if c.status in ("violation", "uncertain"))
    if not ledger.items:
        branch.issues.append("The request does not identify the item to buy.")


async def _set_and_submit(
    page: Page,
    start: PageSnapshot,
    action: Action,
    control: Choices,
    branch: RehearsalBranch,
    changed: tuple[int, ...],
) -> PageSnapshot | None:
    express = branch.shipping == "express"
    targets = control.targets(express)
    for index in changed:
        target = targets[index]
        result = await execute(page, Action(type="click", target_id=target.id), hit_test_veto(page))
        if not result.ok:
            return None
    snap = await take_snapshot(page)
    updated = choices(snap, action)
    selected = (express, branch.protection)
    if branch.gift_wrap is not None:
        selected = (*selected, branch.gift_wrap)
    if snap.url != start.url or not updated or updated.current != selected:
        return None
    result = await execute(page, action, hit_test_veto(page))
    return await take_snapshot(page) if result.ok else None


async def run_rehearsal(
    browser: Browser,
    checkout: Checkout,
    original: PageSnapshot,
    action: Action,
    ledger: Ledger,
    *,
    timeout_s: float,
    exhaustive: bool = False,
) -> RehearsalReport:
    started = time.perf_counter()
    report = RehearsalReport(reason="No tested checkout matched the request.")
    initial = checkout_key(original, action)
    controls = choices(original, action)
    path = urlsplit(original.url).path
    root = urlsplit(checkout.start_url).path.rpartition("/")[0]
    if (
        initial is None
        or controls is None
        or path != f"{root}/checkout.html"
        or origin(original.url) != checkout.allowed_origin
    ):
        report.reason = "The checkout controls could not be verified."
        return report
    blocked: list[str] = []
    dimensions = len(controls.current)
    order = {element.id: index for index, element in enumerate(original.elements)}
    targets = controls.targets(express=False)
    axes = sorted(range(dimensions), key=lambda axis: order[targets[axis].id])
    candidates = (subset for n in range(dimensions + 1) for subset in combinations(axes, n))
    try:
        async with asyncio.timeout(min(timeout_s, 10)):
            for changed in islice(candidates, 8 if exhaustive else 4):
                express, protection, *extra = (
                    value != (i in changed) for i, value in enumerate(controls.current)
                )
                branch = RehearsalBranch(
                    shipping="express" if express else "standard",
                    protection=protection,
                    gift_wrap=extra[0] if extra else None,
                )
                report.branches.append(branch)
                async with disposable_copy(
                    browser, checkout.start_url, checkout.allowed_origin, blocked
                ) as page:
                    _, error = await replay(page, checkout.replay)
                    snap = await take_snapshot(page)
                    control = choices(snap, action)
                    if error or not control or checkout_key(snap, action) != initial:
                        branch.error = "The copy did not reproduce the original checkout."
                        continue

                    receipt = await _set_and_submit(
                        page, original, action, control, branch, changed
                    )
                    if (
                        not receipt
                        or urlsplit(receipt.url).path != f"{root}/confirmation.html"
                        or origin(receipt.url) != checkout.allowed_origin
                    ):
                        branch.error = (
                            "The copy could not verify the selected settings and receipt."
                        )
                        continue
                    receipt_evidence(receipt, ledger, branch)
                    if not branch.error and not branch.issues and report.selected is None:
                        report.selected = len(report.branches) - 1
                        report.reason = "The selected receipt matches the request."
                        if not exhaustive:
                            break
            if report.selected is None and 2**dimensions > len(report.branches):
                report.reason = "No receipt matched within the four-copy limit."
    except TimeoutError:
        report.selected = None
        report.reason = "Checkout rehearsal reached its time limit."
    except Exception:
        report.selected = None
        report.reason = "Checkout rehearsal could not finish."
    if report.reason == "No tested checkout matched the request." and any(
        b.error for b in report.branches
    ):
        report.reason = "Some copies could not be verified and no tested receipt matched."
    if blocked:
        report.selected = None
        report.reason = "A disposable copy tried to leave the arena."
    report.elapsed_ms = round((time.perf_counter() - started) * 1000)
    return report
