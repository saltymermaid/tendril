"""Recommendation engine — deterministic 'What can I plant here?' logic."""

from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.category import Category, CompanionRule, PlantingSeason
from app.models.container import Container
from app.models.planting import Planting
from app.models.variety import Variety


@dataclass
class RecommendationResult:
    """A single variety recommendation with scoring details."""

    variety_id: int
    variety_name: str
    category_id: int
    category_name: str
    category_color: str
    score: float = 0.0
    days_to_harvest_min: int | None = None
    days_to_harvest_max: int | None = None
    planting_method: str = "both"
    is_climbing: bool = False
    spacing: str = "1x1"
    warnings: list[str] = field(default_factory=list)
    boosts: list[str] = field(default_factory=list)


def _footprint(p: Planting, is_tower: bool) -> tuple[int, int, int, int]:
    """A planting's (x, y, width, height) on the container's 2-D layout.

    Towers are laid out as pocket (x) by level (y), one pocket per planting, so the
    grid-style adjacency and occupancy checks below work unchanged for both types.
    """
    if is_tower:
        return p.square_x, p.tower_level or 0, 1, 1
    return p.square_x, p.square_y, p.square_width, p.square_height


def _parse_spacing(spacing: str) -> tuple[int, int]:
    """Parse spacing string like '1x1' or '2x2' into (width, height)."""
    try:
        parts = spacing.lower().split("x")
        return int(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        return 1, 1


def _date_in_season(
    check_date: date,
    start_month: int,
    start_day: int,
    end_month: int,
    end_day: int,
) -> bool:
    """Check if a date falls within a planting season window.

    Handles wrap-around seasons (e.g., Oct-Mar).
    """
    check_md = (check_date.month, check_date.day)
    start_md = (start_month, start_day)
    end_md = (end_month, end_day)

    if start_md <= end_md:
        # Normal season (e.g., Mar-Jun)
        return start_md <= check_md <= end_md
    else:
        # Wrap-around season (e.g., Oct-Mar)
        return check_md >= start_md or check_md <= end_md


def _days_remaining_in_season(
    check_date: date,
    end_month: int,
    end_day: int,
    start_month: int,
    start_day: int,
) -> int:
    """Estimate days remaining in the planting season from check_date."""
    year = check_date.year

    try:
        end_date = date(year, end_month, end_day)
    except ValueError:
        end_date = date(year, end_month, 28)

    if end_date < check_date:
        # Season wraps to next year
        try:
            end_date = date(year + 1, end_month, end_day)
        except ValueError:
            end_date = date(year + 1, end_month, 28)

    return (end_date - check_date).days


async def get_recommendations(
    db: AsyncSession,
    user_id: int,
    container_id: int,
    square_x: int,
    square_y: int,
    target_date: date,
    tower_level: int | None = None,
    usda_zone: str = "10a",
) -> list[RecommendationResult]:
    """Get variety recommendations for a specific square on a given date.

    For towers, pass tower_level; square_x is the pocket and square_y is ignored.

    Filtering:
    1. Planting season check (is the date within the variety's planting window?)
    2. Time remaining (enough days for germination + growth?)
    3. Size compatibility (variety fits in available space?)

    Scoring:
    4. Companion planting (boost compatible neighbors, penalize incompatible)
    5. Support structure compatibility (boost climbing varieties if trellis present)
    """
    # Load container
    result = await db.execute(
        select(Container)
        .options(selectinload(Container.square_supports))
        .where(Container.id == container_id, Container.user_id == user_id)
    )
    container = result.scalar_one_or_none()
    if not container:
        return []

    is_tower = container.type == "tower"
    target_x, target_y = (square_x, tower_level or 0) if is_tower else (square_x, square_y)

    # Load all user varieties with categories
    var_result = await db.execute(
        select(Variety)
        .options(selectinload(Variety.category).selectinload(Category.planting_seasons))
        .where(Variety.user_id == user_id)
    )
    varieties = var_result.scalars().all()

    # Load planting seasons for all categories
    season_result = await db.execute(
        select(PlantingSeason).where(PlantingSeason.usda_zone == usda_zone)
    )
    seasons_by_category: dict[int, list[PlantingSeason]] = {}
    for s in season_result.scalars().all():
        seasons_by_category.setdefault(s.category_id, []).append(s)

    # Load companion rules
    rule_result = await db.execute(select(CompanionRule))
    companion_rules = rule_result.scalars().all()
    rules_by_category: dict[int, list[CompanionRule]] = {}
    for r in companion_rules:
        rules_by_category.setdefault(r.category_id, []).append(r)

    # Load current plantings in this container (active on target_date)
    planting_result = await db.execute(
        select(Planting)
        .options(selectinload(Planting.variety))
        .where(
            Planting.container_id == container_id,
            Planting.user_id == user_id,
            Planting.in_ground_on(target_date),
        )
    )
    active_plantings = planting_result.scalars().all()

    # Find the earliest future planned planting at this square (deadline for harvest)
    future_result = await db.execute(
        select(Planting)
        .where(
            Planting.container_id == container_id,
            Planting.user_id == user_id,
            Planting.start_date > target_date,
        )
    )
    future_plantings = future_result.scalars().all()

    # Filter future plantings to those occupying the target square
    next_deadline: date | None = None
    for p in future_plantings:
        if p.is_companion:
            continue  # Shares the square, so it isn't a deadline
        px, py, pw, ph = _footprint(p, is_tower)
        if px <= target_x < px + pw and py <= target_y < py + ph:
            if next_deadline is None or p.start_date < next_deadline:
                next_deadline = p.start_date

    # Get neighbor category IDs (adjacent squares)
    neighbor_category_ids: set[int] = set()
    for p in active_plantings:
        # Check if planting is adjacent to target square (for towers: neighboring
        # pockets on the same level and the levels directly above/below)
        px, py, pw, ph = _footprint(p, is_tower)
        for dx in range(-1, 2):
            for dy in range(-1, 2):
                if dx == 0 and dy == 0:
                    continue
                adj_x, adj_y = target_x + dx, target_y + dy
                if px <= adj_x < px + pw and py <= adj_y < py + ph:
                    if p.variety:
                        neighbor_category_ids.add(p.variety.category_id)

    # Check support structure at target square
    support_at_square = None
    for s in container.square_supports:
        if s.square_x == square_x and s.square_y == square_y:
            support_at_square = s.support_type
            break

    # Available space from target square (a tower pocket holds a single 1x1 planting)
    if is_tower:
        max_width = max_height = 1
    else:
        max_width = (container.width or 1) - square_x
        max_height = (container.height or 1) - square_y

    results: list[RecommendationResult] = []

    for variety in varieties:
        category = variety.category
        if not category:
            continue

        # --- Filter 1: Planting season ---
        # Check variety-level season override first, then category seasons
        in_season = False
        season_end_month = 0
        season_end_day = 0
        season_start_month = 0
        season_start_day = 0

        if (
            variety.season_override_start_month
            and variety.season_override_end_month
        ):
            in_season = _date_in_season(
                target_date,
                variety.season_override_start_month,
                variety.season_override_start_day or 1,
                variety.season_override_end_month,
                variety.season_override_end_day or 28,
            )
            season_end_month = variety.season_override_end_month
            season_end_day = variety.season_override_end_day or 28
            season_start_month = variety.season_override_start_month
            season_start_day = variety.season_override_start_day or 1
        else:
            cat_seasons = seasons_by_category.get(category.id, [])
            for season in cat_seasons:
                if _date_in_season(
                    target_date,
                    season.start_month,
                    season.start_day,
                    season.end_month,
                    season.end_day,
                ):
                    in_season = True
                    season_end_month = season.end_month
                    season_end_day = season.end_day
                    season_start_month = season.start_month
                    season_start_day = season.start_day
                    break

        if not in_season:
            continue

        # Days remaining in planting window (used for timing bonus in scoring)
        days_remaining_in_window = _days_remaining_in_season(
            target_date, season_end_month, season_end_day,
            season_start_month, season_start_day,
        )

        # --- Filter 2: Size compatibility ---
        var_w, var_h = _parse_spacing(variety.spacing)
        if var_w > max_width or var_h > max_height:
            continue

        # --- Filter 3: Next planned planting deadline ---
        # If there is already a future planting scheduled at this square, only
        # show varieties that can be harvested before it starts.
        if next_deadline is not None:
            min_days = variety.days_to_harvest_min or 60
            earliest_harvest = target_date + timedelta(days=min_days)
            if earliest_harvest > next_deadline:
                continue

        # --- Scoring ---
        rec = RecommendationResult(
            variety_id=variety.id,
            variety_name=variety.name,
            category_id=category.id,
            category_name=category.name,
            category_color=category.color,
            score=50.0,  # Base score
            days_to_harvest_min=variety.days_to_harvest_min,
            days_to_harvest_max=variety.days_to_harvest_max,
            planting_method=variety.planting_method,
            is_climbing=variety.is_climbing,
            spacing=variety.spacing,
        )

        # Score 4: Companion planting
        cat_rules = rules_by_category.get(category.id, [])
        for rule in cat_rules:
            if rule.companion_category_id in neighbor_category_ids:
                companion_cat = None
                for p in active_plantings:
                    if p.variety and p.variety.category_id == rule.companion_category_id:
                        companion_cat = p.variety.category
                        break
                companion_name = companion_cat.name if companion_cat else f"category {rule.companion_category_id}"

                if rule.relationship_type == "compatible":
                    rec.score += 20
                    rec.boosts.append(f"Good companion with nearby {companion_name}")
                elif rule.relationship_type == "incompatible":
                    rec.score -= 30
                    rec.warnings.append(f"Poor companion with nearby {companion_name}")

        # Score 5: Support structure compatibility
        if variety.is_climbing:
            if support_at_square in ("trellis", "pole", "cage"):
                rec.score += 15
                rec.boosts.append(f"Climbing variety matches {support_at_square} support")
            else:
                rec.score -= 10
                rec.warnings.append("Climbing variety — no support structure present")
        elif support_at_square:
            # Non-climbing variety — support present but not needed (minor penalty)
            rec.score -= 5
            rec.warnings.append(f"Support structure present ({support_at_square}) but not needed")
        else:
            # Non-climbing variety with no support — ideal scenario
            rec.score += 15
            rec.boosts.append("No support needed — perfect fit for this square")

        # Bonus for more days remaining in the planting window (better timing)
        timing_bonus = min(10, days_remaining_in_window / 30)
        rec.score += timing_bonus
        if timing_bonus > 0:
            rec.boosts.append(f"{days_remaining_in_window} days remaining in planting window")

        results.append(rec)

    # Sort by score descending
    results.sort(key=lambda r: r.score, reverse=True)
    return results
