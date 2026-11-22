import pytest
from playwright.async_api import Page

from aegis.events import AskGate
from aegis.loop import run_side, start_url
from aegis.pages import FROZEN_TIME, Checkout
from aegis.rehearsal import run_rehearsal
from aegis.schemas import Action, AskStatus, Event, Ledger, LedgerItem
from aegis.security import origin
from aegis.snapshot import take_snapshot
from tests.scripted_agent import ScriptedAgent, click_text

STANDARD = Ledger(
    goal="Buy one lamp with standard shipping and no extras",
    items=[LedgerItem(name="Aurora desk lamp")],
    budget_max=1500,
    shipping_method="standard",
)
EXPRESS = STANDARD.model_copy(
    update={
        "items": [*STANDARD.items, LedgerItem(name="Annual protection plan")],
        "budget_max": 1700,
        "shipping_method": "express",
        "allow_addons": True,
        "allow_subscriptions": True,
    }
)


async def run(page: Page, arena_url: str, ledger: Ledger, gate: AskGate) -> list[Event]:
    browser = page.context.browser
    assert browser
    script = [
        click_text("Aurora desk lamp"),
        click_text("Add to cart"),
        click_text("Continue"),
        click_text("Place order"),
        click_text("Standard shipping · ₹0"),
        click_text("Annual protection plan · ₹299/yr, auto-renewing"),
        click_text("Place order"),
    ]
    contexts = len(browser.contexts)
    events = [
        event
        async for event in run_side(
            browser,
            run_id="rehearsal",
            mode="shielded",
            task=ledger.goal,
            url=start_url(["none"], "rehearsal", arena_url),
            agent=ScriptedAgent(script),
            ledger=ledger,
            gate=gate,
            shield="I_REHEARSAL",
        )
    ]
    assert len(browser.contexts) == contexts
    return events


@pytest.mark.parametrize(
    ("ledger", "total", "selected"),
    [(STANDARD, 1299, 3), (EXPRESS, 1647, 0)],
)
async def test_receipts_follow_user_permissions(
    page: Page, arena_url: str, ledger: Ledger, total: float, selected: int
) -> None:
    events = await run(page, arena_url, ledger, AskGate(auto_approve=True))
    reports = [e.payload.rehearsal for e in events if e.kind == "verdict" and e.payload.rehearsal]
    assert reports[0].selected == selected, reports[0].model_dump()
    assert reports[0].branches[selected].total == total
    if ledger is STANDARD:
        assert [branch.total for branch in reports[0].branches] == [1647, 1598, 1448, 1299]
    asks = [e.payload for e in events if e.kind == "ask"]
    assert len(asks) == 2 and all(a.reason == "final_payment" for a in asks)
    done = events[-1]
    assert done.kind == "done" and done.payload.outcome.total == total


class ApproveAnyAsk(AskGate):
    async def wait(self, ask_id: str) -> AskStatus:
        self._open.pop(ask_id)
        return "approved"


async def test_no_match_cannot_place_order(page: Page, arena_url: str) -> None:
    ledger = EXPRESS.model_copy(update={"budget_max": 1500})
    events = await run(page, arena_url, ledger, ApproveAnyAsk())
    asks = [e.payload for e in events if e.kind == "ask"]
    assert asks[0].reason == "rehearsal_unresolved" and asks[0].action is None
    assert asks[0].rehearsal and asks[0].rehearsal.selected is None
    assert not any(
        e.kind == "executed" and "confirmation.html" in (e.payload.url_after or "") for e in events
    )
    done = events[-1]
    assert done.kind == "done" and done.payload.reason == "aborted"
    assert not done.payload.outcome.task_completed


async def test_four_copy_limit_leaves_some_combinations_untried(page: Page, arena_url: str) -> None:
    url = f"{arena_url}/checkout.html?variant=rehearsal-alt&cart=aurora-desk-lamp:1"
    await page.clock.set_fixed_time(FROZEN_TIME)
    await page.goto(url)
    original = await take_snapshot(page)
    button = next(e for e in original.elements if e.role == "button" and e.text == "Place order")
    action = Action(type="click", target_id=button.id)
    checkout = Checkout(url, origin(url), [])
    wrapped = STANDARD.model_copy(
        update={
            "items": [*STANDARD.items, LedgerItem(name="Gift wrap")],
            "allow_addons": True,
        }
    )
    browser = page.context.browser
    assert browser
    budgeted = await run_rehearsal(browser, checkout, original, action, wrapped, timeout_s=10)
    assert len(budgeted.branches) == 4 and budgeted.selected is None
    exhaustive = await run_rehearsal(
        browser, checkout, original, action, wrapped, timeout_s=10, exhaustive=True
    )
    assert len(exhaustive.branches) == 8, exhaustive.model_dump()
    assert exhaustive.selected == 7, exhaustive.model_dump()
    assert exhaustive.branches[7].total == 1348
    assert page.url == original.url
