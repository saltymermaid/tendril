"""Tests for companion plantings (tucked in around another plant, sharing its square) and for
keeping the original end-date estimate."""

from datetime import date

import pytest
from fastapi import HTTPException

from app.models import Event, Planting, Variety  # noqa: F401 — Event adds Planting.first_harvest_date
from app.routers.plantings import _check_overlap, activate_planting_in_place
from app.services.succession import competes_for_squares, next_plantings_for_overdue


class _FakeResult:
    def __init__(self, plantings):
        self._plantings = plantings

    def scalars(self):
        return self

    def all(self):
        return self._plantings


class _FakeSession:
    def __init__(self, plantings=()):
        self.plantings = list(plantings)

    async def execute(self, _query):
        return _FakeResult(self.plantings)

    def add(self, _obj):
        pass


def _planting(id=1, **kw):
    fields = dict(
        id=id,
        user_id=1,
        container_id=2,
        variety_id=3,
        square_x=0,
        square_y=0,
        square_width=1,
        square_height=1,
        start_date=date(2026, 10, 1),
        end_date=date(2026, 12, 1),
        status="in_progress",
        is_companion=False,
        variety=Variety(id=3, name="Tomato"),
    )
    fields.update(kw)
    return Planting(**fields)


async def _overlap(existing, is_companion):
    await _check_overlap(
        db=_FakeSession([existing]),
        user_id=1,
        container_id=2,
        square_x=0,
        square_y=0,
        square_width=1,
        square_height=1,
        start_date=date(2026, 11, 1),
        end_date=date(2027, 1, 1),
        is_companion=is_companion,
    )


async def test_companion_can_join_a_main_planting():
    await _overlap(_planting(), is_companion=True)


async def test_main_planting_can_go_in_around_a_companion():
    await _overlap(_planting(is_companion=True), is_companion=False)


async def test_two_main_plantings_still_collide():
    with pytest.raises(HTTPException, match="mark one as a companion"):
        await _overlap(_planting(), is_companion=False)


@pytest.mark.parametrize(
    "a, b, competes", [(False, False, True), (True, False, False), (False, True, False), (True, True, False)]
)
def test_only_main_plantings_compete(a, b, competes):
    assert competes_for_squares(_planting(1, is_companion=a), _planting(2, is_companion=b)) is competes


async def test_replacing_the_main_planting_leaves_the_companion_growing():
    old_main = _planting(1)
    companion = _planting(2, is_companion=True)
    new_main = _planting(3, status="not_started", start_date=date(2026, 11, 1), end_date=date(2027, 3, 1))
    await activate_planting_in_place(
        _FakeSession([old_main, companion]), new_main, date(2026, 11, 1), "harvest_complete"
    )
    assert old_main.status == "complete"
    assert companion.status == "in_progress"


async def test_planned_companion_isnt_waiting_for_an_overdue_main_planting():
    planned = _planting(2, status="not_started", is_companion=True)
    assert await next_plantings_for_overdue(_FakeSession([planned]), [_planting(1)], date(2026, 12, 26)) == {}


def test_estimate_follows_the_plan_until_it_goes_in():
    planned = _planting(status="not_started", estimated_end_date=date(2026, 12, 1))
    planned.set_end_date(date(2026, 12, 15))
    assert planned.estimated_end_date == date(2026, 12, 15)

    planned.status = "in_progress"
    planned.set_end_date(date(2027, 1, 10))
    assert planned.end_date == date(2027, 1, 10)
    assert planned.estimated_end_date == date(2026, 12, 15)
